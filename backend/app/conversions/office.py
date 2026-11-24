"""Office converters (Stage 4 Phase 3) — LibreOffice headless.

Word / PowerPoint -> PDF runs through the ``soffice`` binary in a
subprocess. Every conversion gets its own isolated temporary directory:
the input is copied in (so LibreOffice lock files and side effects never
touch the stored upload), the user profile lives in the temp dir
(concurrent conversions never share or lock one profile), and the whole
directory is removed when the conversion finishes — success or failure.

Success is judged by the exit code AND the output file existing and
being a readable PDF — never by stderr, which LibreOffice fills with
harmless warnings (e.g. javaldx when Java is absent). The per-call
timeout comes from ``settings.libreoffice_timeout_seconds`` (180 s by
default, below the 240 s Celery soft limit so a timeout is recorded as
a clean job failure instead of a killed worker).
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

import pymupdf

from app.conversions.registry import ConversionError
from app.core.config import settings

logger = logging.getLogger(__name__)

# Fixed names inside the per-call temp dir: deterministic, and they avoid
# the output-naming collision (soffice writes <input-stem>.pdf, so two
# inputs sharing a stem would overwrite each other in one directory).
_INPUT_NAME = "input"
_OUTPUT_NAME = "input.pdf"


def _ensure_output(output_path: Path) -> None:
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise ConversionError(
            "The conversion did not produce a file. Please try again."
        )


def _convert_to_pdf(input_path: Path, input_ext: str, output_path: Path) -> None:
    """Convert one Office file to PDF with headless LibreOffice.

    ``input_ext`` is the file's extension (``.docx`` / ``.pptx``); the
    input is copied into a fresh temp dir as ``input<ext>`` and the
    produced ``input.pdf`` is moved to ``output_path``. The temp dir —
    input copy, LibreOffice profile, lock files, everything — is removed
    on the way out.
    """
    timeout = settings.libreoffice_timeout_seconds
    binary = settings.libreoffice_binary
    with tempfile.TemporaryDirectory(prefix="fileflow-lo-") as tmp:
        tmp_path = Path(tmp)
        staged = tmp_path / f"{_INPUT_NAME}{input_ext}"
        try:
            shutil.copyfile(input_path, staged)
        except OSError:
            raise ConversionError(
                "The document could not be read. Please try again."
            ) from None
        profile = tmp_path / "lo-profile"
        # Minimal environment for the child process (Stage 5, P1-13):
        # LibreOffice needs HOME (isolated here) and PATH only. The
        # parent's DATABASE_URL, JWT_SECRET_KEY, SMTP credentials and
        # other secrets are deliberately NOT inherited.
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        cmd = [
            binary,
            "--headless",
            "--norestore",
            f"-env:UserInstallation=file://{profile}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_path),
            str(staged),
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError:
            logger.error("libreoffice binary not found: %s", binary)
            raise ConversionError(
                "The document converter is not available right now. "
                "Please try again later."
            ) from None
        except OSError:
            raise ConversionError(
                "The document converter could not be started. "
                "Please try again later."
            ) from None
        try:
            _, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Kill the whole process group: soffice forks, and killing
            # only the parent would leave the children running.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
            logger.warning(
                "libreoffice conversion timed out after %s s", timeout
            )
            raise ConversionError(
                "The document took too long to convert. "
                "Please try a smaller file."
            ) from None
        if proc.returncode != 0:
            logger.error(
                "libreoffice failed with exit code %s: %s",
                proc.returncode,
                stderr.decode("utf-8", "replace")[-1000:],
            )
            raise ConversionError(
                "The document could not be converted. "
                "Please check the file and try again."
            )
        produced = tmp_path / _OUTPUT_NAME
        if not produced.exists() or produced.stat().st_size == 0:
            logger.error(
                "libreoffice exited 0 but produced no PDF (exit %s)",
                proc.returncode,
            )
            raise ConversionError(
                "The document could not be converted. "
                "Please check the file and try again."
            )
        try:
            shutil.move(str(produced), str(output_path))
        except OSError:
            raise ConversionError(
                "The converted file could not be saved. Please try again."
            ) from None
    # The output must be a readable PDF with at least one page; a
    # degenerate document can otherwise "succeed" with an empty file.
    try:
        doc = pymupdf.open(str(output_path))
    except Exception:
        output_path.unlink(missing_ok=True)
        raise ConversionError(
            "The document could not be converted. "
            "Please check the file and try again."
        ) from None
    try:
        if len(doc) == 0:
            output_path.unlink(missing_ok=True)
            raise ConversionError(
                "The document could not be converted. "
                "Please check the file and try again."
            )
    finally:
        doc.close()


def word_to_pdf(input_path: Path, output_path: Path, options: dict) -> None:
    """Convert a Word document to PDF (LibreOffice headless).

    Limitation: LibreOffice renders ordinary documents faithfully, but
    fonts matter — documents using Calibri/Cambria fall back to
    metric-compatible substitutes unless those fonts are installed
    (the Docker image includes them). Complex elements (embedded OLE
    objects, unusual macros) may not render identically. Macro-enabled
    documents are rejected earlier, at upload validation.
    """
    _convert_to_pdf(input_path, ".docx", output_path)
    _ensure_output(output_path)


def pptx_to_pdf(input_path: Path, output_path: Path, options: dict) -> None:
    """Convert a PowerPoint presentation to PDF (LibreOffice headless).

    Limitation: slides render one PDF page each. LibreOffice renders
    ordinary slides faithfully, but transitions, animations, and
    embedded media are not preserved (a PDF has no playback), and
    complex elements may not render identically. Macro-enabled
    presentations are rejected earlier, at upload validation.
    """
    _convert_to_pdf(input_path, ".pptx", output_path)
    _ensure_output(output_path)
