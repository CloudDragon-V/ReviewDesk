"""Resolve the original pond art from the shared source tree or native release."""
import sys
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[1] / 'web/src/assets/fishing'
_ROOT = Path(sys._MEIPASS) / 'resources/fishing' if hasattr(sys, '_MEIPASS') else _SOURCE


def asset(name: str) -> Path:
    """Look up a packaged file by an internal name, never a user-supplied path."""
    return _ROOT / name
