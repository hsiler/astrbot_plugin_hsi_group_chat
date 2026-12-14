"""Pytest configuration ensuring the root plugin package is importable."""

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from tests import ensure_plugin_package

ensure_plugin_package()
