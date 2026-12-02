"""GUI smoke test: drive the example statement through the worker thread and
assert the window reaches the Done state.

Skipped when PySide6 or pytest-qt is missing (the GUI is an optional extra),
and when the examples/ folder is absent (same pattern as the other tests).
Runs headless via the offscreen Qt platform.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
# The submodule, not the package: an emptied-out pytestqt/ directory (an
# antivirus quarantine leaves one behind) still imports as a namespace package,
# and the test would then fail on the missing qtbot fixture instead of skipping.
pytest.importorskip("pytestqt.plugin")

from PySide6.QtCore import QSize  # noqa: E402

from ibkr_to_xero.gui import ConvertPage  # noqa: E402
from ibkr_to_xero.gui import window as main_window  # noqa: E402


@pytest.mark.parametrize(("platform", "inset"), [("darwin", True), ("win32", False)])
def test_the_app_icon_keeps_apples_margin_on_macos_only(qtbot, monkeypatch, platform, inset):
    """macOS draws the Dock icon without padding, so the icon the app hands it must leave
    Apple's margin (25 px at 256 px), as the bundle's .icns does; Windows' bleeds."""
    monkeypatch.setattr(main_window.sys, "platform", platform)
    image = main_window.app_icon().pixmap(QSize(256, 256)).toImage()
    assert not image.isNull()
    edge = image.pixelColor(12, 128).alpha()  # inside the margin, halfway down the left side
    assert (edge == 0) is inset


def test_gui_conversion_reaches_done(statement_csv, tmp_path, qtbot):
    window = ConvertPage()
    qtbot.addWidget(window)

    # Select the statement and target a scratch output dir (not examples/).
    window._load_statement(statement_csv)
    window._output_edit.setText(str(tmp_path))
    assert window._convert_button.isEnabled()

    window._start_conversion()
    # Busy immediately, then Done once the worker finishes on its thread.
    qtbot.waitUntil(
        lambda: window._stack.currentIndex() == 2 and window._result is not None,
        timeout=15000,
    )

    assert (tmp_path / "AUD.csv").exists()
    assert (tmp_path / "USD.csv").exists()
    assert "account U" in window._report_view.toPlainText()
