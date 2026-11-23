"""pytest bootstrap: make ``backend/`` importable as a package root so tests
can ``from app.main import app`` without an installed package.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
