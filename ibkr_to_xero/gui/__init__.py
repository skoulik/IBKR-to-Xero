"""The desktop window: a tab per account of the store, and a tab converting a downloaded
statement (plan 2026-12-01). PySide6 is an optional extra (D43).

Implements: AD-062
"""

try:
    import PySide6  # noqa: F401
except ImportError as exc:  # pragma: no cover - exercised only without PySide6
    raise ImportError(
        "The ibkr2xero GUI requires PySide6. Install it with: "
        "pip install ibkr-to-xero[gui]"
    ) from exc

from .convert_page import ConvertPage
from .window import MainWindow, main

__all__ = ["ConvertPage", "MainWindow", "main"]
