"""Makes `import fixtures` explicit for the test modules.

pytest already inserts this directory into sys.path because a conftest.py
exists here (rootdir-based insertion also happens to work, but that's an
implementation detail of pytest's default import mode -- this file makes the
behavior intentional and survives a switch to `importmode=importlib`).
"""

from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = str(Path(__file__).parent)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)
