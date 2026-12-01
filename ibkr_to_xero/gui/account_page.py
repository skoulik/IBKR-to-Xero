"""An account's tab: its status and balances, Fetch and Export, the results (plan 2026-12-01).

Every operation runs on the tab's worker, one at a time in the window, and every question
is a dialog between two operations (step 5: operations never ask). The tab rereads the
account after each action and holds nothing between them (D21).

Implements: AD-147
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import subprocess
import sys
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import texts
from ..model import fmt_number
from ..operations import (
    Balance,
    DoesNotJoin,
    Exported,
    ExportPeriod,
    Fetched,
    NotAvailable,
    Operations,
    Refetched,
    Status,
)
from ..store import GRANULARITIES, Ledger
from .dialogs import (
    ERROR_STYLE,
    DateDialog,
    RangeDialog,
    RefetchDialog,
    XeroDatesDialog,
    change_text,
    date_edit,
    qdate,
    refetch_lines,
)
from .worker import Worker

if TYPE_CHECKING:
    from .window import MainWindow

_DAY = dt.timedelta(days=1)


def _money(amount: Decimal) -> str:
    return f"{amount.quantize(Decimal('0.01')):,}"


@dataclasses.dataclass(frozen=True)
class _State:
    status: Status
    periods: list[ExportPeriod]
    balance: Balance | None


class AccountPage(QWidget):
    """One account of the store, as a tab of the window."""

    def __init__(self, window: MainWindow, ledger: Ledger, name: str) -> None:
        super().__init__()
        self._window = window
        self.ledger = ledger
        self.name = name
        self.worker = Worker(self)
        self.worker.done.connect(self._done)
        self.worker.failed.connect(self._failed)
        self.worker.progress.connect(self._progress_text)
        self._then: Callable[[object], None] = lambda _: None
        self._on_error: Callable[[BaseException], bool] | None = None
        self._nothing = ""
        self._what = ""
        self._ibkr = ""
        self._started = 0.0
        self.state: _State | None = None
        self.fetch_next = False  # fetch once the account has been read: a new account
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._build()

    # --- Layout ---------------------------------------------------------------------

    def _build(self) -> None:
        self.account_label = QLabel()
        # The two boxes: what is fetched, and what is exported (Sergei, 2026-12-01).
        self.stored_value, self.available_value, self.fetched_value = QLabel(), QLabel(), QLabel()
        self.frequency_value, self.exported_value, self.next_value = QLabel(), QLabel(), QLabel()
        for label in (self.stored_value, self.available_value, self.fetched_value,
                      self.frequency_value, self.exported_value, self.next_value):
            label.setWordWrap(True)
        self.account_button = QToolButton()
        self.account_button.setText("Account")
        self.account_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.account_button.setMenu(self._account_menu())
        top = QHBoxLayout()
        top.addWidget(self.account_label, stretch=1)
        top.addWidget(self.account_button)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Currency", "IBKR's cash"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 8)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setStyleSheet(
            "QHeaderView::section { font-weight: bold; padding: 4px 6px; border: none; "
            "border-bottom: 1px solid palette(mid); background-color: palette(button); }")
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # The balance follows the date as it is picked, once the picking has paused.
        self.balance_day = date_edit(self._window.today(), today=self._window.today())
        self._balance_timer = QTimer(self)
        self._balance_timer.setSingleShot(True)
        self._balance_timer.setInterval(350)
        self._balance_timer.timeout.connect(self._balance_due)
        self.balance_day.dateChanged.connect(lambda _: self._balance_timer.start())
        self.either_side = QPushButton()
        self.either_side.setFlat(True)
        self.either_side.setStyleSheet("QPushButton { color: palette(link); }")
        self.either_side.clicked.connect(self._show_either_side)
        self.either_side.hide()
        balance_row = QHBoxLayout()
        balance_row.addWidget(QLabel("IBKR's cash at the end of"))
        balance_row.addWidget(self.balance_day)
        balance_row.addWidget(self.either_side)
        balance_row.addStretch(1)

        self.fetch_button = QToolButton()
        self.fetch_button.setText("Fetch")
        self.fetch_button.setToolTip("Fetch what IBKR has closed since the stored data ends.")
        self.fetch_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        fetch_menu = QMenu(self)
        # Lambdas throughout: Qt hands a slot the button's "checked" flag, which a method
        # with an optional first parameter would take for it.
        fetch_menu.addAction("Re-fetch a range…", lambda: self.refetch_range())
        self.fetch_button.setMenu(fetch_menu)
        self.fetch_button.clicked.connect(lambda: self.fetch())
        self.export_button = QToolButton()
        self.export_button.setText("Export")
        self.export_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.export_menu = QMenu(self)
        self.export_button.setMenu(self.export_menu)
        self.export_button.clicked.connect(self.export)
        for button in (self.fetch_button, self.export_button):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setStyleSheet("QToolButton { font-weight: 600; padding: 3px 12px; }")
        fetch_box = _box("Fetch", [("Stored locally:", self.stored_value),
                                   ("Available at IBKR:", self.available_value),
                                   ("Last fetched:", self.fetched_value)], self.fetch_button)
        export_box = _box("Export", [("Frequency:", self.frequency_value),
                                     ("Exported:", self.exported_value),
                                     ("Next:", self.next_value)], self.export_button)
        # One width for both boxes' label columns and both buttons, so that the values line
        # up across the boxes and the buttons match (Sergei, 2026-12-01).
        labels = fetch_box.labels + export_box.labels
        column = max(label.sizeHint().width() for label in labels)
        for label in labels:
            label.setMinimumWidth(column)
        for button in (self.fetch_button, self.export_button):
            button.setFixedWidth(column)
        boxes = QHBoxLayout()
        boxes.addWidget(fetch_box, stretch=1)
        boxes.addWidget(export_box, stretch=1)

        self.progress_text = ""  # what is running, shown in the window's status bar

        self.results = QTextBrowser()
        self.results.setPlaceholderText(
            "Fetch catches up with what IBKR has closed. Export writes the CSVs for Xero, "
            "from the day after the last export; its arrow offers earlier periods and a "
            "custom range. What they did shows here.")
        self.results.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
        self.results.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.links = QHBoxLayout()
        self.open_folder = QPushButton("Open folder")
        self.open_folder.clicked.connect(self._open_folder)
        self.open_folder.hide()
        self._folder: Path | None = None
        self._report: Path | None = None
        bottom = QHBoxLayout()
        bottom.addLayout(self.links, stretch=1)
        bottom.addWidget(self.open_folder)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.addLayout(top)
        layout.addLayout(boxes)
        layout.addLayout(balance_row)
        layout.addWidget(self.table)
        layout.addWidget(self.results, stretch=1)
        layout.addLayout(bottom)

    def _account_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction("Rename…", lambda: self._window.rename_account(self))
        menu.addAction("Replace the Flex token…", self._replace_token)
        menu.addAction("Change the Flex query ID…", self._change_query)
        menu.addAction("GST rate…", self._change_gst)
        exports = menu.addMenu("Exports")
        group = QActionGroup(self)
        self._granularity: dict[str, QAction] = {}
        for granularity in GRANULARITIES:
            action = exports.addAction(granularity.capitalize())
            action.setCheckable(True)
            group.addAction(action)
            action.triggered.connect(lambda _, g=granularity: self._save(granularity=g))
            self._granularity[granularity] = action
        menu.addSeparator()
        menu.addAction("Remove this account…", lambda: self._window.remove_account(self))
        return menu

    # --- Running an operation -----------------------------------------------------------

    def ops(self) -> Operations:
        return self._window.operations(self.ledger, self.worker.report)

    @property
    def busy(self) -> bool:
        return self.worker.running

    @property
    def fetching(self) -> bool:
        """Waiting on IBKR, which can take minutes: closing asks before abandoning it."""
        return self.busy and "IBKR" in self._what

    def run(self, call: Callable[[], object], then: Callable[[object], None], *, what: str,
            nothing: str = "", on_error: Callable[[BaseException], bool] | None = None) -> bool:
        """Start one operation; False when another is running in the window."""
        if not self._window.claim(self, what):
            return False
        self._then, self._on_error, self._nothing, self._what = then, on_error, nothing, what
        self._ibkr = ""
        self._started = time.monotonic()
        self._tick()
        self._timer.start()
        self.worker.start(call)
        return True

    def _finish(self) -> None:
        self._timer.stop()
        self.progress_text = ""
        self._window.release(self)

    def _done(self, result: object) -> None:
        self.worker.settle()
        self._finish()
        self._then(result)

    def _failed(self, error: BaseException) -> None:
        self.worker.settle()
        self._finish()
        if self._on_error is not None and self._on_error(error):
            return
        self.show_error(error, self._nothing)

    def _tick(self) -> None:
        elapsed = int(time.monotonic() - self._started)
        text = f"{self._what}… {elapsed // 60}:{elapsed % 60:02d}"
        if self._ibkr:
            text += f" · IBKR: {self._ibkr}"
        self.progress_text = text
        self._window.show_progress(self, text)

    def _progress_text(self, text: str) -> None:
        self._ibkr = text
        self._tick()

    def set_actions_enabled(self, enabled: bool) -> None:
        state = self.state
        set_up = bool(state and state.status.set_up)
        stored = bool(state and state.status.first)
        self.fetch_button.setEnabled(enabled and set_up)
        self.export_button.setEnabled(enabled and stored)
        self.account_button.setEnabled(enabled)

    # --- Reading the account ------------------------------------------------------------

    def refresh(self) -> None:
        """Reread the account (D21): its status, periods and the balance at the stored end."""
        def read() -> _State:
            ops = self.ops()
            status = ops.status()
            periods = ops.export_periods() if status.first else []
            balance = ops.balance() if status.first else None
            return _State(status, periods, balance)

        self.run(read, self._show_state, what="Reading the account")

    def _show_state(self, state: _State) -> None:
        self.state = state
        status = state.status
        accounts = ", ".join(f"{a} (base {b})" for a, b in status.accounts.items())
        self.account_label.setText(f"<b>{status.name}</b>"
                                   + (f" · IB account {accounts}" if accounts else ""))
        self._fill_boxes(state)
        self._granularity[status.granularity].setChecked(True)
        self._fill_table(state)
        self._fill_export_menu(state)
        if state.balance is not None:
            self.balance_day.blockSignals(True)  # set from the account, not picked
            self.balance_day.setMinimumDate(qdate(status.first - _DAY))
            self.balance_day.setMaximumDate(qdate(status.last))
            self.balance_day.setDate(qdate(state.balance.day))
            self.balance_day.blockSignals(False)
        self.balance_day.setEnabled(state.balance is not None)
        self.set_actions_enabled(True)
        if self.fetch_next and status.set_up:
            self.fetch_next = False
            self.fetch()

    def _fill_boxes(self, state: _State) -> None:
        """The Fetch box: stored, available, last fetched. The Export box: frequency,
        exported, next (Sergei, 2026-12-01)."""
        status = state.status
        if not status.set_up:
            self.stored_value.setText("no Flex token and query ID yet: see the Account menu")
        elif status.first:
            self.stored_value.setText(f"{status.first} to {status.last}")
        else:
            self.stored_value.setText("nothing yet: the first fetch takes the last 365 days, "
                                      "up to twenty minutes at IBKR")
        available = f"to {status.available_to}"
        if status.first and status.available_to:
            behind = (status.available_to - status.last).days
            available += " · up to date" if behind <= 0 else f" · {behind} day(s) to fetch"
        self.available_value.setText(available)
        self.available_value.setToolTip("The last day IBKR is likely to have closed: yesterday "
                                        "in New York. A fetch finds out for sure.")
        self.fetched_value.setText(f"{status.last_fetched.astimezone():%Y-%m-%d %H:%M}"
                                   if status.last_fetched else "never")

        self.frequency_value.setText(
            "flexible: whatever is fetched" if status.granularity == "flexible"
            else status.granularity)
        if status.to_ask:
            self.exported_value.setText(
                f"the last date already in Xero is needed for {', '.join(status.to_ask)}")
        else:
            self.exported_value.setText(_exported_text(status.exported_through)
                                        if status.first else "nothing yet")
        new = [p for p in state.periods if not p.exported]
        if status.next_export:
            start, end = status.next_export
            ready = " · ready" + (f" ({len(new)} periods)" if len(new) > 1 else "")
            self.next_value.setText(f"{start} to {end}{ready}")
        elif status.next_period:
            start, end = status.next_period
            self.next_value.setText(f"{start} to {end} · not ready at IBKR")
        else:
            self.next_value.setText("nothing new: fetch first" if status.first else "")

    def _fill_table(self, state: _State) -> None:
        # Only the cash at the picked day: the last exported date, another date, is in the
        # export line, where it cannot be read as the balance's date (Sergei, 2026-12-01).
        status, balance = state.status, state.balance
        currencies = sorted(set(status.exported_through) | set(status.to_ask)
                            | set(balance.cash if balance else ()))
        self.table.setRowCount(len(currencies))
        for row, currency in enumerate(currencies):
            cash = balance.cash.get(currency) if balance else None
            for column, text in enumerate((currency, "" if cash is None else _money(cash))):
                item = QTableWidgetItem(text)
                if column == 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                          | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)
        rows = min(len(currencies), 6) or 1
        self.table.setFixedHeight(self.table.horizontalHeader().height()
                                  + rows * self.table.verticalHeader().defaultSectionSize()
                                  + 2 * self.table.frameWidth())
        if balance is not None:
            count = sum(len(lines) for lines in balance.either_side.values())
            self.either_side.setText(f"{count} line(s) dated and reported either side of it…")
            self.either_side.setVisible(count > 0)

    def _fill_export_menu(self, state: _State) -> None:
        menu = self.export_menu
        menu.clear()
        status = state.status
        if state.periods:
            newest_year = state.periods[0].end.year
            years: dict[int, QMenu] = {}
            for period in state.periods:
                target = menu
                if period.end.year < newest_year:
                    target = years.get(period.end.year)
                    if target is None:
                        target = years[period.end.year] = menu.addMenu(str(period.end.year))
                label = period.label + ("  (exported)" if period.exported else "")
                target.addAction(label, lambda p=period: self._export_period(p))
            menu.addSeparator()
        menu.addAction("Custom range…", self.custom_range)
        new = [p for p in state.periods if not p.exported]
        if status.granularity == "flexible":
            tip = f"Export everything not yet exported, up to {status.last}."
        elif new:
            tip = f"Export up to the end of {new[0].label}."
        else:
            tip = "Nothing new to export yet; the menu exports an earlier period again."
        self.export_button.setToolTip(tip)

    # --- Fetching -----------------------------------------------------------------------

    def fetch(self, start: dt.date | None = None) -> None:
        self.run(lambda: self.ops().fetch(start), self._fetched, what="Fetching from IBKR",
                 nothing="Nothing more was kept.", on_error=self._fetch_failed)

    def _fetched(self, result: Fetched) -> None:
        lines = [f"Fetched {a} to {b}." for a, b in result.added] or [
            f"Up to date: IBKR has closed no day after {result.through} yet."]
        self.show_text("\n".join(lines))
        if result.to_ask:
            self.ask_xero(result.to_ask)
        else:
            self.refresh()

    def _fetch_failed(self, error: BaseException) -> bool:
        first_run = self.state is not None and self.state.status.first is None
        if isinstance(error, NotAvailable) and first_run and "start later" in str(error):
            dialog = DateDialog(self, "A younger account",
                                f"{error}\nWhen does its history start?",
                                self._window.today() - dt.timedelta(days=180),
                                self._window.today() - _DAY, self._window.today())
            if dialog.exec():
                self.fetch(dialog.day)
            else:
                self.show_error(error, "Nothing more was kept.")
            return True
        if isinstance(error, DoesNotJoin) and self.state and self.state.status.last:
            self.show_error(error, "Nothing more was kept.")
            last = self.state.status.last
            answer = QMessageBox.question(
                self, "The cash does not join",
                "Something already stored has changed at IBKR. Re-fetch the stored days "
                f"before {last + _DAY} to see what?")
            if answer == QMessageBox.StandardButton.Yes:
                self.refetch_range(max(self.state.status.first, last - 6 * _DAY), last)
            return True
        return False

    def ask_xero(self, currencies: list[str], then: Callable[[], None] | None = None) -> None:
        """The first run's question (D12, D73), then fetching back to the dates given."""
        dialog = XeroDatesDialog(self, currencies, self._window.today())
        if not dialog.exec():
            self.refresh()
            return
        dates, balances = dialog.dates, dialog.balances

        def answer():
            ops = self.ops()
            ops.set_xero_dates(dates, balances)
            back = ops.fetch_back()
            return back, ops.check_xero_balances() if balances else []

        def answered(result):
            back, checks = result
            lines = [f"Fetched back {a} to {b}." for a, b in back.added]
            lines += [_check_text(check) for check in checks if check.currency in balances]
            if lines:
                self.show_text("\n".join(lines), append=True)
            if back.to_ask:
                self.ask_xero(back.to_ask, then)
            elif then is not None:
                then()
            else:
                self.refresh()

        self.run(answer, answered, what="Fetching back to the dates in Xero",
                 nothing="Nothing more was kept.")

    def refetch_range(self, start: dt.date | None = None, end: dt.date | None = None) -> None:
        status = self.state.status if self.state else None
        if not status or not status.first:
            return
        end = end or status.last
        start = start or max(status.first, end - 6 * _DAY)
        dialog = RangeDialog(self, "Re-fetch a range",
                             "Each stored period the range touches is fetched again, whole, "
                             "and compared with what is stored. Nothing is kept unless you say.",
                             start, end, status.first, status.last, "Re-fetch",
                             self._window.today())
        if not dialog.exec():
            return
        start, end = dialog.start, dialog.end
        self.run(lambda: self.ops().refetch(start, end), self._refetched,
                 what="Re-fetching from IBKR", nothing="Nothing was kept.")

    def _refetched(self, refetched: Refetched) -> None:
        self.show_text("\n".join(refetch_lines(refetched)))
        if not refetched.changed or not RefetchDialog(self, refetched).exec():
            self.show_text("Not kept.", append=True)
            return

        def kept(_):
            exported = [c for p in refetched.periods for c in p.changes if c.exported]
            lines = ["Kept."]
            if exported:
                lines.append("Already exported, so correct these in Xero by hand if they were "
                             "imported:")
                lines += [f"  {change_text(c)}" for c in exported]
            self.show_text("\n".join(lines), append=True)
            self.refresh()

        self.run(lambda: self.ops().keep(refetched), kept, what="Keeping the re-fetch",
                 nothing="Nothing was kept.")

    # --- Exporting ----------------------------------------------------------------------

    def export(self) -> None:
        """A click: what is new, up to the newest period available (D71)."""
        if self.state and self.state.status.to_ask:
            self.ask_xero(self.state.status.to_ask, then=self.export)
            return
        self._export(None, None)

    def _export_period(self, period: ExportPeriod) -> None:
        if period.exported:
            if not self._confirm_repeat(period.start):
                return
            self._export(period.start, period.end)
        else:
            self._export(None, period.end)

    def custom_range(self) -> None:
        status = self.state.status if self.state else None
        if not status or not status.first:
            return
        marks = [m for m in status.exported_through.values() if m is not None]
        start = min(max(min(marks) + _DAY, status.first), status.last) if marks else status.first
        new = [p for p in self.state.periods if not p.exported]
        end = new[0].end if new else status.last
        dialog = RangeDialog(self, "Export a range",
                             "Every transaction IBKR reported in the range, dated by its own "
                             "date.", start, max(start, end), status.first, status.last, "Export",
                             self._window.today())
        if not dialog.exec():
            return
        if dialog.start <= max(marks, default=status.first - _DAY) and not self._confirm_repeat(
                dialog.start):
            return
        self._export(dialog.start, dialog.end)

    def _confirm_repeat(self, start: dt.date) -> bool:
        marks = self.state.status.exported_through
        again = sorted(c for c, m in marks.items() if m is not None and start <= m)
        if not again:
            return True
        answer = QMessageBox.question(
            self, "Export again?",
            texts.REPEAT_WARNING.format(currencies=", ".join(again), start=start)
            + "\n\nExport it again?")
        return answer == QMessageBox.StandardButton.Yes

    def _export(self, start: dt.date | None, end: dt.date | None) -> None:
        self.run(lambda: self.ops().export(start, end), self._exported, what="Exporting",
                 nothing="No output files were written.")

    def _exported(self, exported: Exported) -> None:
        self.show_text(exported.report.rstrip())
        self._set_links(exported)
        self.refresh()

    # --- The balance --------------------------------------------------------------------

    def _balance_due(self) -> None:
        if self.busy or self._window.busy_elsewhere(self):
            self._balance_timer.start()  # once the running operation is done
            return
        self.show_balance()

    def show_balance(self) -> None:
        day = self.balance_day.date().toPython()

        def shown(balance: Balance) -> None:
            if self.state is not None:
                self.state = dataclasses.replace(self.state, balance=balance)
                self._fill_table(self.state)

        self.run(lambda: self.ops().balance(day), shown, what="Working out the balance")

    def _show_either_side(self) -> None:
        balance = self.state.balance if self.state else None
        if balance is None:
            return
        lines = [f"Dated and reported either side of {balance.day} — what Xero's balance, by "
                 "transaction date, may differ by:"]
        for currency, side in sorted(balance.either_side.items()):
            for line in side:
                lines.append(f"  {currency} {line.date} {fmt_number(line.amount)} "
                             f"{line.description} (reported {line.report_date})")
        self.show_text("\n".join(lines))

    # --- The account's settings -----------------------------------------------------------

    def _save(self, **changes) -> None:
        try:
            with self.ledger.locked():
                self.ledger.save_settings(dataclasses.replace(self.ledger.settings(), **changes))
        except Exception as error:  # a busy account, a damaged file: say so
            self.show_error(error, "Nothing was changed.")
            return
        self.refresh()

    def _replace_token(self) -> None:
        token, ok = QInputDialog.getText(self, "Replace the Flex token",
                                         texts.TOKEN_HINT + "\nThe new token:",
                                         QLineEdit.EchoMode.Password)
        if ok and token.strip():
            self._save(flex_token=token.strip())

    def _change_query(self) -> None:
        current = self.ledger.settings().flex_query_id
        query, ok = QInputDialog.getText(self, "Change the Flex query ID", "The query ID:",
                                         QLineEdit.EchoMode.Normal, current)
        if ok and query.strip():
            self._save(flex_query_id=query.strip())

    def _change_gst(self) -> None:
        rate = self.ledger.settings().gst_rate * 100
        value, ok = QInputDialog.getDouble(
            self, "GST rate", "The GST rate in percent (Australia's is 10):", float(rate),
            0, 99.99, 2)
        if ok:
            self._save(gst_rate=(Decimal(str(value)) / 100).normalize())

    # --- Results ------------------------------------------------------------------------

    def show_text(self, text: str, *, append: bool = False) -> None:
        if not append:
            self._clear_links()
            self.results.setStyleSheet("")
            self.results.setPlainText(text)
        else:
            self.results.append(text)

    def show_error(self, error: BaseException, nothing: str) -> None:
        self._clear_links()
        self.results.setStyleSheet(f"QTextBrowser {{ {ERROR_STYLE} }}")
        self.results.setPlainText(f"{error}\n\n{nothing}".rstrip())

    def _clear_links(self) -> None:
        while self.links.count():
            widget = self.links.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        self.open_folder.hide()
        self._folder = self._report = None

    def _set_links(self, exported: Exported) -> None:
        self._clear_links()
        for path in [f.path for f in exported.files] + [exported.report_path]:
            if path is None:
                continue
            button = QPushButton(path.name)
            button.setFlat(True)
            button.setToolTip(f"Open {path}")
            button.setStyleSheet("QPushButton { color: palette(link); text-decoration: underline; }")
            button.clicked.connect(
                lambda _=False, p=path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(p))))
            self.links.addWidget(button)
        self.links.addStretch(1)
        self._folder, self._report = exported.folder, exported.report_path
        self.open_folder.setVisible(exported.folder is not None)

    def _open_folder(self) -> None:
        if self._folder is None:
            return
        if sys.platform == "win32" and self._report is not None:
            subprocess.run(f'explorer /select,"{self._report}"')
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._folder)))


def _box(title: str, rows: list[tuple[str, QLabel]], button: QToolButton) -> QGroupBox:
    """A group box of label-value rows, its button under them."""
    box = QGroupBox(title)
    form = QFormLayout()
    form.setContentsMargins(0, 0, 0, 0)
    form.setVerticalSpacing(3)
    for name, value in rows:
        form.addRow(name, value)
    box.labels = [form.labelForField(value) for _, value in rows]
    buttons = QHBoxLayout()
    buttons.addWidget(button)
    buttons.addStretch(1)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(8, 6, 8, 8)
    layout.addLayout(form)
    layout.addLayout(buttons)
    return box


def _exported_text(marks: dict[str, dt.date | None]) -> str:
    """The last exported date: one date when every currency shares it, as after the first
    export they do; else per currency."""
    if not marks:
        return "nothing yet"
    if len(set(marks.values())) == 1:
        (mark,) = set(marks.values())
        return "nothing yet" if mark is None else f"to {mark}"
    return ", ".join(
        f"{c} {'nothing yet' if m is None else f'to {m}'}" for c, m in sorted(marks.items()))


def _check_text(check) -> str:
    if check.ibkr is None:
        return f"{check.currency}: the stored data does not reach {check.day}; not checked."
    if check.matches:
        return f"{check.currency}: Xero's {_money(check.xero)} on {check.day} matches IBKR."
    lines = [f"{check.currency}: Xero's {_money(check.xero)} on {check.day} differs from "
             f"IBKR's {_money(check.ibkr)}; dated and reported either side of it:"]
    lines += [f"  {line.date} {fmt_number(line.amount)} {line.description} "
              f"(reported {line.report_date})" for line in check.either_side]
    return "\n".join(lines)
