"""Test package bootstrap registering the repository root as `astrbot_plugin_hsi_group_chat`."""

import sys
from pathlib import Path
from types import ModuleType

PACKAGE_NAME = 'astrbot_plugin_hsi_group_chat'
REPO_ROOT = Path(__file__).resolve().parents[1]


def ensure_plugin_package():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    if PACKAGE_NAME not in sys.modules:
        pkg = ModuleType(PACKAGE_NAME)
        pkg.__path__ = [str(REPO_ROOT)]
        pkg.__file__ = str(REPO_ROOT / '__init__.py')
        pkg.__package__ = PACKAGE_NAME
        sys.modules[PACKAGE_NAME] = pkg


ensure_plugin_package()
