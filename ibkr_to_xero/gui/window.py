"""The window: a tab per account of the store, a tab converting a downloaded statement, a
`+` adding an account, and the store's menu (plan 2026-12-01, the window; D15).

Implements: AD-145, AD-062, AD-074
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import sys
from collections.abc import Callable
from importlib import resources
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QTabWidget,
    QToolButton,
    QWidget,
)

from .. import texts, vault
from ..flex_client import FlexClient
from ..operations import Operations
from ..store import (
    CannotRemember,
    NoStore,
    PasswordNeeded,
    Store,
    StoreError,
    WrongPassword,
    default_folder,
)
from .account_page import AccountPage
from .convert_page import ConvertPage
from .dialogs import AddAccountDialog, NewPasswordDialog, PasswordPanel

# The scrypt cost of a new password; tests make it cheap.
STORE_COST = vault.DEFAULT_COST


def app_version() -> str:
    try:
        return version("ibkr-to-xero")
    except PackageNotFoundError:  # running from a source tree without metadata
        return "dev"


def cog_icon(color: QColor, size: int = 64) -> QIcon:
    """A settings cog, painted: no font is relied on to hold the glyph."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(size / 2, size / 2)
    body = QPainterPath()
    body.addEllipse(QPointF(0, 0), size * 0.32, size * 0.32)
    for tooth in range(8):
        path = QPainterPath()
        path.addRoundedRect(QRectF(-size * 0.08, -size * 0.47, size * 0.16, size * 0.2), 2, 2)
        body = body.united(QTransform().rotate(tooth * 45).map(path))
    hole = QPainterPath()
    hole.addEllipse(QPointF(0, 0), size * 0.13, size * 0.13)
    painter.fillPath(body.subtracted(hole), color)
    painter.end()
    return QIcon(pixmap)


def app_icon() -> QIcon:
    """The window and taskbar icon, shipped as package data (packaging/create_icon.py).

    On macOS the application's icon is the Dock's, replacing the bundle's, and macOS
    draws it without padding: the Mac gets the tile inset on Apple's grid, as in the
    .icns, where a full-bleed one stood a fifth larger than every other app's.
    """
    name = "app-icon-macos.png" if sys.platform == "darwin" else "app-icon.png"
    icon = resources.files("ibkr_to_xero") / "resources" / name
    with resources.as_file(icon) as path:
        return QIcon(str(path)) if path.is_file() else QIcon()


class MainWindow(QMainWindow):
    """The tabs, the store's menu and the password; one operation at a time.

    `folder` is the store's (default: the one for this user); `client_factory`, `now` and
    `exports_root` pass to Operations — the testing seams.
    """

    def __init__(
        self,
        folder: Path | None = None,
        *,
        client_factory: Callable[[str], FlexClient] = FlexClient,
        now: Callable[[], dt.datetime] | None = None,
        exports_root: Path | None = None,
    ) -> None:
        super().__init__()
        self.folder = Path(folder) if folder else default_folder()
        self._client_factory = client_factory
        self._now = now
        self._exports_root = exports_root
        self.store: Store | None = None
        self.locked = False
        self._busy: AccountPage | None = None
        self._first_fetch: str | None = None
        self._close_when_free = False
        self.setWindowTitle(f"ibkr2xero {app_version()}")
        self.setWindowIcon(app_icon())
        self.resize(860, 640)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.convert_page = ConvertPage()
        self._plus = QWidget()
        self._previous = 0
        self.store_button = QToolButton()
        ink = QColor(self.palette().color(QPalette.ColorRole.WindowText))
        ink.setAlpha(170)
        self.store_button.setIcon(cog_icon(ink))
        self.store_button.setIconSize(QSize(16, 16))
        self.store_button.setToolTip("Settings: the store's password, starting over, about")
        self.store_button.setAutoRaise(True)
        self.store_button.setStyleSheet(
            "QToolButton { padding: 2px 6px; }"
            "QToolButton::menu-indicator { image: none; width: 0px; }")
        self.store_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.store_button.setMenu(self._store_menu())
        self.tabs.setCornerWidget(self.store_button, Qt.Corner.TopRightCorner)
        self.setCentralWidget(self.tabs)
        # What is running, at the foot of the window, with an indeterminate bar beside it.
        self.status_text = QLabel()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(160)
        self.progress.setMaximumHeight(12)
        self.progress.hide()
        self.statusBar().addWidget(self.status_text, 1)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().setStyleSheet(
            "QStatusBar { border-top: 1px solid palette(mid); padding: 1px 4px; }"
            "QStatusBar::item { border: none; }")
        self._open_store()

    # --- The store ----------------------------------------------------------------------

    def _open_store(self) -> None:
        try:
            self.store, self.locked = Store.open(self.folder), False
        except NoStore:
            self.store, self.locked = None, False
        except PasswordNeeded:
            self.store, self.locked = None, True
        self._rebuild()

    def _unlock(self, password: str, remember: bool) -> None:
        try:
            self.store = Store.open(self.folder, password)
        except WrongPassword:
            self._password_panel.wrong("The password is wrong.")
            return
        except StoreError as error:
            self._password_panel.wrong(str(error))
            return
        self.locked = False
        if remember:
            self._remember(True)
        self._rebuild()

    def _remember(self, on: bool) -> None:
        try:
            self.store.set_remembered(on)
        except CannotRemember as error:
            QMessageBox.warning(self, "Not remembered", str(error))
        self._remember_action.setChecked(self.store.remembered)

    def today(self) -> dt.date:
        """Today where the window is, by the clock it was given."""
        return self._now().astimezone().date() if self._now else dt.date.today()

    def busy_elsewhere(self, page: AccountPage) -> bool:
        return self._busy is not None and self._busy is not page

    def operations(self, ledger, progress: Callable[[str], None]) -> Operations:
        """Implements: AD-149"""
        return Operations(self.store, ledger, client_factory=self._client_factory,
                          now=self._now, progress=progress, exports_root=self._exports_root)

    # --- Tabs ---------------------------------------------------------------------------

    def pages(self) -> list[AccountPage]:
        return [self.tabs.widget(i) for i in range(self.tabs.count())
                if isinstance(self.tabs.widget(i), AccountPage)]

    def _rebuild(self, select: str | None = None) -> None:
        self.tabs.blockSignals(True)
        while self.tabs.count():
            widget = self.tabs.widget(0)
            self.tabs.removeTab(0)
            if widget is not self.convert_page and widget is not self._plus:
                widget.deleteLater()
        pages: list[AccountPage] = []
        if self.locked:
            self._password_panel = PasswordPanel(str(self.folder))
            self._password_panel.unlock.connect(self._unlock)
            self._password_panel.start_over.connect(self.start_over)
            self.tabs.addTab(self._password_panel, "Accounts")
        elif self.store is not None:
            for entry in self.store.ledgers():
                page = AccountPage(self, self.store.ledger(entry.id), entry.name)
                pages.append(page)
                self.tabs.addTab(page, entry.name)
        self.tabs.addTab(self.convert_page, "Convert a statement")
        self.tabs.addTab(self._plus, "+")
        self.tabs.setTabToolTip(self.tabs.count() - 1, "Add an account")
        chosen = next((i for i, p in enumerate(pages) if p.name == select), 0)
        self.tabs.setCurrentIndex(chosen)
        self._previous = chosen
        self.tabs.blockSignals(False)
        self._update_store_menu()
        for page in pages:
            page.set_actions_enabled(False)
            if page.name == self._first_fetch:
                page.fetch_next = True  # a new account: its first fetch starts at once
        self._first_fetch = None
        current = self.tabs.currentWidget()
        if isinstance(current, AccountPage):
            current.refresh()

    def _tab_changed(self, index: int) -> None:
        if self.tabs.widget(index) is self._plus:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(self._previous)
            self.tabs.blockSignals(False)
            self.add_account()
            return
        self._previous = index
        page = self.tabs.widget(index)
        if isinstance(page, AccountPage) and self._busy is None:
            page.refresh()  # D21: reread before acting

    # --- One operation at a time ----------------------------------------------------------

    def claim(self, page: AccountPage, what: str) -> bool:
        if self._busy is not None and self._busy is not page:
            return False
        if self._busy is page and page.busy:
            return False
        self._busy = page
        for other in self.pages():
            other.set_actions_enabled(False)
        self.store_button.setEnabled(False)
        return True

    def release(self, page: AccountPage) -> None:
        if self._busy is page:
            self._busy = None
        for other in self.pages():
            other.set_actions_enabled(True)
        self.store_button.setEnabled(True)
        self.progress.hide()
        self.status_text.clear()
        if self._close_when_free:
            # Asked to close while it worked; tied to the window, so it lapses with it.
            QTimer.singleShot(0, self, self.close)

    def show_progress(self, page: AccountPage, text: str) -> None:
        """What an account's operation is doing, in the status bar."""
        self.status_text.setText(f"{page.name}: {text}")
        self.progress.show()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        """A fetch, which IBKR may take minutes over, is abandoned if the user says so; any
        other operation takes seconds, and closing waits for it (plan 2026-12-01)."""
        page = self._busy
        if page is None or not page.busy:
            event.accept()
            return
        if not page.fetching:
            self._close_when_free = True
            event.ignore()
            return
        answer = QMessageBox.question(
            self, "Still fetching",
            f"{page.name}: {page.progress_text}\n\nClosing now abandons it: a report is kept "
            "only once it has been checked, so nothing half-done is kept. Close anyway?")
        if answer == QMessageBox.StandardButton.Yes:
            event.accept()
        else:
            event.ignore()

    # --- Accounts -----------------------------------------------------------------------

    def add_account(self) -> None:
        if self.locked:
            QMessageBox.information(self, "The store is locked",
                                    "Open the store with its password first.")
            return
        taken = [e.name for e in self.store.ledgers()] if self.store else []
        dialog = AddAccountDialog(self, new_store=self.store is None, taken=taken)
        if not dialog.exec():
            return
        try:
            if self.store is None:
                self.store = Store.create(self.folder, dialog.password.text(), cost=STORE_COST)
                if dialog.remember.isChecked():
                    self._remember(True)
            ledger = self.store.add_ledger(dialog.name.text().strip())
            with ledger.locked():
                ledger.save_settings(dataclasses.replace(
                    ledger.settings(),
                    flex_token=dialog.token.text().strip(),
                    flex_query_id=dialog.query.text().strip(),
                    granularity=dialog.granularity.currentText(),
                ))
        except (StoreError, ValueError) as error:
            QMessageBox.warning(self, "Not added", str(error))
            return
        name = dialog.name.text().strip()
        self._first_fetch = name
        self._rebuild(select=name)

    def rename_account(self, page: AccountPage) -> None:
        name, ok = QInputDialog.getText(self, "Rename", "The account's new name:",
                                        QLineEdit.EchoMode.Normal, page.name)
        if not ok or not name.strip() or name.strip() == page.name:
            return
        try:
            self.store.rename_ledger(page.ledger.id, name.strip())
        except (StoreError, ValueError) as error:
            QMessageBox.warning(self, "Not renamed", str(error))
            return
        self._rebuild(select=name.strip())

    def remove_account(self, page: AccountPage) -> None:
        typed, ok = QInputDialog.getText(
            self, "Remove this account",
            f"{texts.REMOVE_WARNING}\n\nType the account's name, {page.name!r}, to remove it:")
        if not ok:
            return
        if typed.strip().casefold() != page.name.casefold():
            QMessageBox.information(self, "Not removed", "The name typed is not the account's.")
            return
        try:
            self.store.remove_ledger(page.ledger.id)
        except StoreError as error:
            QMessageBox.warning(self, "Not removed", str(error))
            return
        self._rebuild()

    # --- The store's menu ---------------------------------------------------------------

    def _store_menu(self) -> QMenu:
        menu = QMenu(self)
        self._password_action = menu.addAction("Change the password…", self.change_password)
        self._remember_action = QAction("Remember the password on this computer", self)
        self._remember_action.setCheckable(True)
        self._remember_action.triggered.connect(self._remember)
        menu.addAction(self._remember_action)
        menu.addAction("Start over…", self.start_over)
        menu.addSeparator()
        menu.addAction("About", self._about)
        return menu

    def _update_store_menu(self) -> None:
        open_ = self.store is not None
        self._password_action.setEnabled(open_)
        self._remember_action.setEnabled(open_)
        self._remember_action.setChecked(open_ and self.store.remembered)

    def change_password(self) -> None:
        dialog = NewPasswordDialog(self, "Change the password")
        dialog.remember.setChecked(self.store.remembered)
        if not dialog.exec():
            return
        try:
            self.store.change_password(dialog.password.text(), cost=STORE_COST)
        except StoreError as error:
            QMessageBox.warning(self, "Not changed", str(error))
            return
        self._remember(dialog.remember.isChecked())

    def start_over(self) -> None:
        if not (self.folder / "store.key").exists():
            QMessageBox.information(self, "Start over", "There is no store yet.")
            return
        dialog = NewPasswordDialog(self, "Start over", texts.START_OVER_WARNING)
        if not dialog.exec():
            return
        try:
            self.store = Store.start_over(self.folder, dialog.password.text(), cost=STORE_COST)
        except StoreError as error:
            QMessageBox.warning(self, "Not started over", str(error))
            return
        self.locked = False
        if dialog.remember.isChecked():
            self._remember(True)
        self._rebuild()

    def _about(self) -> None:
        QMessageBox.about(
            self, "About",
            f"<b>ibkr2xero {app_version()}</b><br>Interactive Brokers statements and Flex "
            "reports into Xero bank-statement CSVs, reconciled or nothing.<br><br>"
            f"The store: {self.folder}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ibkr2xero-gui")
    parser.add_argument("--store", type=Path, default=None, metavar="DIR",
                        help="the store's folder (default: the one for this user)")
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if sys.platform == "win32":
        # Without an explicit AppUserModelID the taskbar groups the window under
        # the host interpreter and shows its icon instead of ours.
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("skoulik.ibkr2xero")
    app = QApplication.instance() or QApplication([sys.argv[0], *qt_args])
    app.setWindowIcon(app_icon())
    window = MainWindow(args.store)
    window.show()
    return app.exec()
