"""Server-side upload validation (Stage 2).

Nothing here trusts the client: the extension is checked against the
conversion's allowlist, the file's *content* is sniffed from its header
bytes (never the client-supplied ``Content-Type``), the size is enforced
from config, and the original filename is rejected if it contains any
path separator, ``..``, or is absolute. A file that fails any check is
rejected before it is stored or converted.
"""

from __future__ import annotations

import io
import zipfile

from app.core.config import settings

# Extensions the platform accepts at all (per-conversion subsets apply).
ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".txt", ".csv", ".xlsx", ".docx", ".pptx", ".jpg", ".jpeg", ".png", ".webp"}
)


class ValidationError(ValueError):
    """User-safe validation failure (message is shown to the user)."""


# OOXML (Office Open XML) type markers: entries that must be present
# inside the ZIP container for the claimed type. [Content_Types].xml is
# mandatory in every valid OOXML package, so it is required alongside
# the type marker — a ZIP that merely happens to contain a file named
# word/document.xml is not a Word document.
_OOXML_MARKERS: dict[str, str] = {
    ".docx": "word/document.xml",
    ".pptx": "ppt/presentation.xml",
    ".xlsx": "xl/workbook.xml",
}
_OOXML_CONTENT_TYPES = "[Content_Types].xml"

# A macro project inside an Office file means the document can execute
# code; embedded files with executable extensions are the same risk.
# Both are rejected outright — FileFlow never runs document macros and
# never needs to accept a file that can carry them.
_MACRO_ENTRY = "vbaproject.bin"
_EXECUTABLE_SUFFIXES: frozenset[str] = frozenset(
    {
        ".exe",
        ".dll",
        ".bat",
        ".cmd",
        ".sh",
        ".ps1",
        ".js",
        ".vbs",
        ".scr",
        ".com",
        ".msi",
        ".jar",
    }
)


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

    ``.xlsx`` here means "ZIP container" only — DOCX, PPTX and XLSX are
    all ZIPs, so the real Office type is resolved by ``inspect_ooxml``
    from the full file contents (see ``validate_file``).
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
        # ZIP container — could be .docx, .pptx or .xlsx (Office Open XML).
        return ".xlsx"
    # Plain text (TXT/CSV): must decode as UTF-8 without NUL bytes.
    try:
        text = header.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return ".txt"  # caller distinguishes .txt vs .csv by extension


# Decompression-bomb guards (Stage 5, P1-8): a small ZIP can expand
# enormously when opened. An Office file with more entries, or more
# total uncompressed bytes, than these caps is rejected at upload —
# before LibreOffice or openpyxl ever opens it.
MAX_OOXML_ENTRIES = 1_000
MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 512 MB
MAX_OOXML_ENTRY_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MB


def inspect_ooxml(contents: bytes) -> str:
    """Identify an Office Open XML document from its full ZIP contents.

    Returns ``.docx``, ``.pptx`` or ``.xlsx`` when the ZIP contains the
    required internal markers for that type. Raises ``ValidationError``
    for anything else: a ZIP that is not an Office document at all
    (e.g. a renamed archive), a malformed/truncated ZIP, a document
    missing its mandatory markers, a macro-enabled document
    (``vbaProject.bin``), or a document embedding executable files.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(contents)) as zf:
            names = zf.namelist()
            infos = zf.infolist()
    except zipfile.BadZipFile:
        raise ValidationError(
            "This Office file could not be read — it may be corrupt or "
            "in an unsupported format. Please check the file and try again."
        ) from None
    if len(names) > MAX_OOXML_ENTRIES:
        raise ValidationError(
            "This Office file contains too many files inside it to be "
            "checked safely. Please try a smaller document."
        )
    total_uncompressed = 0
    for info in infos:
        if info.file_size > MAX_OOXML_ENTRY_UNCOMPRESSED_BYTES:
            raise ValidationError(
                "This Office file contains a file inside it that is too "
                "large to be checked safely. Please try a smaller document."
            )
        total_uncompressed += info.file_size
    if total_uncompressed > MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES:
        raise ValidationError(
            "This Office file expands to too much data to be checked "
            "safely. Please try a smaller document."
        )
    if not names:
        raise ValidationError(
            "This Office file is empty and cannot be converted."
        )
    lowered = [name.lower() for name in names]
    if any(name.rsplit("/", 1)[-1] == _MACRO_ENTRY for name in lowered):
        raise ValidationError(
            "Macro-enabled Office documents are not supported. Please "
            "save the file without macros and try again."
        )
    for name in lowered:
        if any(name.endswith(suffix) for suffix in _EXECUTABLE_SUFFIXES):
            raise ValidationError(
                "This Office file contains embedded executable content, "
                "which is not supported."
            )
    if _OOXML_CONTENT_TYPES.lower() not in lowered:
        raise ValidationError(
            "This file is not a supported Office document — it is "
            "missing the required document structure."
        )
    for ext, marker in _OOXML_MARKERS.items():
        if marker in lowered:
            return ext
    raise ValidationError(
        "This file is not a supported Office document (Word, "
        "PowerPoint or Excel). Please check the file and try again."
    )


def validate_file(
    filename: str,
    header: bytes,
    size_bytes: int,
    allowed_exts: set[str],
    max_size_bytes: int | None = None,
    contents: bytes | None = None,
    plan_name: str | None = None,
) -> str:
    """Validate one uploaded file; return its normalised extension.

    Raises ``ValidationError`` with a user-safe message on any failure:
    bad filename, disallowed extension, size over the limit, or content
    whose sniffed type does not match the claimed extension.

    ``contents`` is the full file bytes. It is required when the file
    is a ZIP container (``.docx``/``.pptx``/``.xlsx``): the header alone
    cannot tell the Office types apart, so the full contents are
    inspected for the required internal markers. Without it, an Office
    file is rejected rather than trusted on its extension alone. For
    ``.txt``/``.csv`` the full contents are decoded as UTF-8 here, so
    invalid bytes past the first 8 KB (and empty CSVs) are rejected at
    upload instead of failing in the worker. ``plan_name`` (e.g.
    ``"Free"`` / ``"Pro"``) names the plan in the size error; without
    it the message says "Your plan limit".
    """
    validate_original_filename(filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ext = f".{ext}" if ext else ""
    if ext == ".jpeg":
        ext = ".jpg"  # canonical form; sniffing also reports .jpg
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"Files ending in {ext or '(no extension)'} are not supported. "
            "Supported formats: PDF, TXT, CSV, XLSX, DOCX, PPTX, JPG, PNG, WebP."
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
        # P2-2: name the caller's actual plan, never a hardcoded one.
        if plan_name:
            limit_msg = (
                f"The {plan_name} plan limit is "
                f"{limit / 1024 / 1024:.0f} MB per file."
            )
        else:
            limit_msg = (
                f"Your plan limit is {limit / 1024 / 1024:.0f} MB per file."
            )
        raise ValidationError(
            f"This file is too large ({size_bytes / 1024 / 1024:.1f} MB). "
            f"{limit_msg}"
        )
    # P1-13: text formats are validated on their FULL contents, not
    # just the first 8 KB — a .txt/.csv that is valid UTF-8 for 8 KB
    # and invalid afterwards (or an empty CSV) must fail here at
    # upload, not later in the worker.
    if ext in (".txt", ".csv") and contents is not None:
        try:
            full_text = contents.decode("utf-8")
        except UnicodeDecodeError:
            raise ValidationError(
                "This text file is not valid UTF-8 text. Please save "
                "it as UTF-8 and try again."
            ) from None
        if "\x00" in full_text:
            raise ValidationError(
                "This file could not be read — it may be corrupt or in an "
                "unsupported format. Please check the file and try again."
            )
        if ext == ".csv" and not full_text.strip():
            raise ValidationError(
                "This CSV file is empty. Please upload a CSV file "
                "with at least one row of data."
            )
    sniffed = sniff_mime(header)
    if sniffed is None:
        raise ValidationError(
            "This file could not be read — it may be corrupt or in an "
            "unsupported format. Please check the file and try again."
        )
    if sniffed == ".xlsx":
        # ZIP container: resolve the real Office type from the contents.
        # A renamed archive, a macro-enabled document, or a ZIP that is
        # not an Office document is rejected here, never trusted.
        if contents is None:
            raise ValidationError(
                "This Office file could not be verified. Please try "
                "uploading it again."
            )
        actual = inspect_ooxml(contents)
        if actual != ext:
            raise ValidationError(
                f"This file's contents are a {actual} document, not a "
                f"{ext} file. Please check the file and try again."
            )
        return ext
    # .txt and .csv share the text sniff result.
    compatible = {ext, ".txt"} if ext in (".txt", ".csv") else {ext}
    if sniffed not in compatible:
        raise ValidationError(
            f"This file's contents do not match its {ext} extension. "
            "Please check the file and try again."
        )
    return ext
