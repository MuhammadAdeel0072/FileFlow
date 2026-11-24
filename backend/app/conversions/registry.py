"""Conversion registry — the single contract every converter must follow.

Design
------
A converter is a plain callable with this signature::

    def handler(input_path: Path, output_path: Path, options: dict) -> None:
        ...

- ``input_path`` is a validated, already-stored upload (never the raw
  user-supplied filename — see the security rules in docs/ARCHITECTURE.md).
- ``output_path`` is the file the converter must produce; it must exist and
  be non-empty on success, otherwise the job fails.
- ``options`` carries only validated, whitelisted conversion settings
  (e.g. rotation degrees, page ranges, image quality).
- Handlers must be synchronous and side-effect free apart from writing
  ``output_path``; they run inside Celery workers with CPU/memory/time
  limits, never inside an HTTP request handler.
- Handlers must raise ``ConversionError`` (or a subclass) for any failure
  that is the file's fault (corrupt input, unsupported content) so the job
  layer can report a user-facing message instead of a stack trace.

Registration
------------
``register(name, input_exts, output_exts, handler)`` declares one directed
conversion (e.g. ``"pdf-to-word"``, ``{".pdf"}``, ``{".docx"}``). The
registry refuses duplicate names only — two conversions may share an
input/output format pair, in which case ``find()`` returns the first
one registered. Only converters registered here are ever advertised
to users — the frontend tool catalogue must never list a conversion
the registry does not contain.

Stage 1: this module is the contract only. No converters are registered.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class ConversionError(Exception):
    """Raised by a converter when a conversion cannot be completed.

    ``user_message`` is safe to show to the user; ``detail`` (if any) is for
    logs only and must never contain server filesystem paths.
    """

    def __init__(self, user_message: str, detail: str = "") -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail


class Converter(Protocol):
    """The callable interface every converter implements."""

    def __call__(
        self, input_path: Path, output_path: Path, options: dict
    ) -> None: ...


@dataclass(frozen=True)
class Conversion:
    """One registered, directed conversion (input format(s) -> output format)."""

    name: str
    input_exts: frozenset[str]
    output_exts: frozenset[str]
    handler: Callable[[Path, Path, dict], None]
    description: str = ""
    # Honest limitation note shown to users, e.g. "Complex PDF layouts may
    # reflow". Empty means no known limitation beyond the libraries' fidelity.
    limitations: str = ""


def _normalise_exts(exts: set[str] | frozenset[str]) -> frozenset[str]:
    return frozenset(e.lower() if e.startswith(".") else f".{e.lower()}" for e in exts)


class ConversionRegistry:
    """Holds every implemented conversion and resolves them by name/format."""

    def __init__(self) -> None:
        self._by_name: dict[str, Conversion] = {}

    def register(
        self,
        name: str,
        input_exts: set[str] | frozenset[str],
        output_exts: set[str] | frozenset[str],
        handler: Callable[[Path, Path, dict], None],
        description: str = "",
        limitations: str = "",
    ) -> Conversion:
        """Register one directed conversion.

        Raises:
            ValueError: if ``name`` is already registered or any extension
                set is empty. Overlapping input/output format pairs are
                NOT refused — only the name must be unique (``find()``
                returns the first match for a pair).
        """
        if name in self._by_name:
            raise ValueError(f"conversion already registered: {name!r}")
        in_exts = _normalise_exts(input_exts)
        out_exts = _normalise_exts(output_exts)
        if not in_exts or not out_exts:
            raise ValueError("input_exts and output_exts must both be non-empty")
        conversion = Conversion(
            name=name,
            input_exts=in_exts,
            output_exts=out_exts,
            handler=handler,
            description=description,
            limitations=limitations,
        )
        self._by_name[name] = conversion
        return conversion

    def get(self, name: str) -> Conversion | None:
        """Return the conversion registered under ``name``, or ``None``."""
        return self._by_name.get(name)

    def find(self, input_ext: str, output_ext: str) -> Conversion | None:
        """Resolve a conversion by input/output extension, or ``None``."""
        in_ext = next(iter(_normalise_exts({input_ext})))
        out_ext = next(iter(_normalise_exts({output_ext})))
        for conversion in self._by_name.values():
            if in_ext in conversion.input_exts and out_ext in conversion.output_exts:
                return conversion
        return None

    def list_all(self) -> list[Conversion]:
        """All registered conversions, sorted by name (for the tool catalogue)."""
        return sorted(self._by_name.values(), key=lambda c: c.name)

    def __len__(self) -> int:
        return len(self._by_name)


# The process-wide registry. Converters import this and register at import
# time from their module (Stage 2+); app code never constructs a second one.
registry = ConversionRegistry()
