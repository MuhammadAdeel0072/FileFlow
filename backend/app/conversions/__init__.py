"""FileFlow conversion engine package.

Stage 1: the registry contract only — no converters are implemented yet.
Stage 2 registers the first real converters (PDF merge/split, TXT, images,
CSV/Excel) against this interface; nothing outside the registry needs to
change when a new format pair is added.
"""

from app.conversions.registry import ConversionRegistry, Converter

__all__ = ["ConversionRegistry", "Converter"]
