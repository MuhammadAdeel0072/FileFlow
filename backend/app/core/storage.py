"""File storage helpers (Stage 2).

Rules enforced here, per docs/ARCHITECTURE.md security rules:

- Stored filenames are always ``<uuid4><ext>`` — the original filename is
  never used as a storage path and never trusted for anything but display.
- Files live under ``<storage_path>/uploads/<job_id>/`` and
  ``<storage_path>/outputs/<job_id>/``. ``job_id`` is a server-generated
  UUID, so the path cannot be influenced by the user.
- Every path handed back is resolved and checked to stay inside the
  storage root (defence in depth against traversal, even if a caller
  passes a hostile name).
"""

from __future__ import annotations

import uuid
from pathlib import Path

from app.core.config import settings


def storage_root() -> Path:
    """The storage root, created on first use."""
    root = Path(settings.storage_path)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_join(root: Path, *parts: str) -> Path:
    """Join parts under ``root`` and refuse any escape (traversal guard)."""
    target = (root.joinpath(*parts)).resolve()
    if not str(target).startswith(str(root.resolve()) + "/") and target != root.resolve():
        raise ValueError("path escapes storage root")
    return target


def random_filename(extension: str) -> str:
    """A randomised storage filename: ``<uuid4><lowercase .ext>``."""
    ext = extension.lower()
    if not ext.startswith("."):
        ext = f".{ext}"
    return f"{uuid.uuid4().hex}{ext}"


def upload_path(job_id: str, extension: str) -> Path:
    """Fresh randomised path for one uploaded file of a job."""
    root = storage_root()
    directory = _safe_join(root, "uploads", job_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / random_filename(extension)


def output_path(job_id: str, extension: str) -> Path:
    """Fresh randomised path for a job's converted output file."""
    root = storage_root()
    directory = _safe_join(root, "outputs", job_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / random_filename(extension)


def stored_file_path(kind: str, job_id: str, stored_filename: str) -> Path:
    """Resolve a stored filename back to its on-disk path.

    ``kind`` is ``"uploads"`` or ``"outputs"``. The filename must be a bare
    name (no separators, no ``..``); anything else raises ValueError.
    """
    if kind not in ("uploads", "outputs"):
        raise ValueError("unknown storage kind")
    if "/" in stored_filename or "\\" in stored_filename or ".." in stored_filename:
        raise ValueError("invalid stored filename")
    root = storage_root()
    return _safe_join(root, kind, job_id, stored_filename)


def friendly_output_filename(original_filename: str, output_ext: str) -> str:
    """Display/download filename: sanitised original stem + output ext.

    Strips path separators and control characters; falls back to
    ``"converted"`` for an empty stem. Used only for the
    ``Content-Disposition`` header and the UI — never as a storage path.
    """
    stem = Path(original_filename).stem if original_filename else ""
    safe = "".join(c for c in stem if c.isalnum() or c in ("-", "_", " ", ".")).strip()
    safe = safe.replace(" ", "_") or "converted"
    ext = output_ext.lower()
    if not ext.startswith("."):
        ext = f".{ext}"
    return f"{safe}{ext}"
