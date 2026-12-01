"""The window's questions: adding an account, the password, the Xero dates and balances,
a date range, a re-fetch's changes. Operations never ask (step 5); these ask between them.

Implements: AD-148
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QTextCharFormat
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import texts
from ..model import fmt_number
from ..operations import Refetched
from ..store import GRANULARITIES

ERROR_STYLE = "color: #d32f2f;"


def qdate(day: dt.date) -> QDate:
    return QDate(day.year, day.month, day.day)


def date_edit(day: dt.date, minimum: dt.date | None = None,
              maximum: dt.date | None = None, today: dt.date | None = None) -> QDateEdit:
    """A date field with a calendar, today marked in it."""
    edit = QDateEdit(qdate(day))
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy-MM-dd")
    if minimum:
        edit.setMinimumDate(qdate(minimum))
    if maximum:
        edit.setMaximumDate(qdate(maximum))
    mark = QTextCharFormat()
    mark.setFontWeight(QFont.Weight.Bold)
    mark.setFontUnderline(True)
    mark.setBackground(QColor(255, 196, 0, 90))
    edit.calendarWidget().setDateTextFormat(qdate(today or dt.date.today()), mark)
    return edit


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: palette(mid);")
    return label


def _error() -> QLabel:
    label = QLabel()
    label.setWordWrap(True)
    label.setStyleSheet(ERROR_STYLE)
    label.hide()
    return label


def _password_field() -> QLineEdit:
    field = QLineEdit()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    return field


class AddAccountDialog(QDialog):
    """An account's name, its Flex query ID and token, and its granularity; when there is no
    store yet, its password too (D9, D15, D72)."""

    def __init__(self, parent: QWidget | None, *, new_store: bool, taken: list[str]) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add an account")
        self._taken = {name.casefold() for name in taken}
        self._new_store = new_store
        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("as it should appear on its tab")
        self.query = QLineEdit()
        self.query.setPlaceholderText("the number Client Portal shows for the query")
        self.token = _password_field()
        self.granularity = QComboBox()
        self.granularity.addItems(GRANULARITIES)
        form.addRow("Name:", self.name)
        form.addRow("Flex query ID:", self.query)
        form.addRow("Flex token:", self.token)
        form.addRow("", _hint(texts.TOKEN_HINT + " It is kept encrypted and never shown again."))
        form.addRow("Exports:", self.granularity)
        self.password = self.again = None
        self.remember = QCheckBox("Remember on this computer")
        if new_store:
            self.password, self.again = _password_field(), _password_field()
            form.addRow(_hint("Fetched reports are kept in an encrypted store on this computer. "
                              "Choose its password."))
            form.addRow("Password:", self.password)
            form.addRow("The same again:", self.again)
            form.addRow("", self.remember)
            form.addRow("", _hint(texts.REMEMBER_WARNING))
        self.error = _error()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add and fetch")
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        self.setMinimumWidth(460)

    def _check(self) -> None:
        name = self.name.text().strip()
        problem = None
        if not name:
            problem = "The account needs a name."
        elif name.casefold() in self._taken:
            problem = f"There is already an account named {name!r}."
        elif not self.query.text().strip():
            problem = "The Flex query ID is needed."
        elif not self.token.text().strip():
            problem = "The Flex token is needed."
        elif self._new_store and not self.password.text():
            problem = "A password cannot be empty."
        elif self._new_store and self.password.text() != self.again.text():
            problem = "The two passwords differ."
        if problem:
            self.error.setText(problem)
            self.error.show()
            return
        self.accept()


class PasswordPanel(QWidget):
    """In place of the accounts while the store is locked, once per launch (D9)."""

    unlock = Signal(str, bool)  # the password, remember it
    start_over = Signal()

    def __init__(self, folder: str) -> None:
        super().__init__()
        self.password = _password_field()
        self.password.returnPressed.connect(self._submit)
        self.remember = QCheckBox("Remember on this computer")
        self.error = _error()
        button = QPushButton("Open")
        button.clicked.connect(self._submit)
        button.setFixedHeight(self.password.sizeHint().height())  # level with the field
        forgotten = QPushButton("Forgotten it? Start over…")
        forgotten.setFlat(True)
        forgotten.clicked.connect(self.start_over.emit)
        row = QHBoxLayout()
        row.addWidget(self.password, stretch=1)
        row.addWidget(button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.addStretch(1)
        layout.addWidget(QLabel("<b>The store of fetched reports is locked.</b>"))
        layout.addWidget(_hint(f"In {folder}"))
        layout.addWidget(QLabel("Its password:"))
        layout.addLayout(row)
        layout.addWidget(self.remember)
        layout.addWidget(_hint(texts.REMEMBER_WARNING))
        layout.addWidget(self.error)
        layout.addWidget(forgotten, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(2)

    def _submit(self) -> None:
        if self.password.text():
            self.unlock.emit(self.password.text(), self.remember.isChecked())

    def wrong(self, message: str) -> None:
        self.password.clear()
        self.error.setText(message)
        self.error.show()


class NewPasswordDialog(QDialog):
    """A new password, typed twice: changing it (D63) or starting over (D62)."""

    def __init__(self, parent: QWidget | None, title: str, note: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.password, self.again = _password_field(), _password_field()
        self.remember = QCheckBox("Remember on this computer")
        form = QFormLayout()
        if note:
            form.addRow(_hint(note))
        form.addRow("New password:", self.password)
        form.addRow("The same again:", self.again)
        form.addRow("", self.remember)
        form.addRow("", _hint(texts.REMEMBER_WARNING))
        self.error = _error()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        self.setMinimumWidth(420)

    def _check(self) -> None:
        if not self.password.text():
            self.error.setText("A password cannot be empty.")
        elif self.password.text() != self.again.text():
            self.error.setText("The two differ.")
        else:
            self.accept()
            return
        self.error.show()


class XeroDatesDialog(QDialog):
    """Per currency, the last date already in Xero — or nothing yet, with a date to export
    from — and, recommended, Xero's balance on it (D12, D73)."""

    def __init__(self, parent: QWidget | None, currencies: list[str], today: dt.date) -> None:
        super().__init__(parent)
        self.setWindowTitle("What Xero already has")
        default = today.replace(day=1) - dt.timedelta(days=1)  # the end of last month
        self._rows: dict[str, tuple[QDateEdit, QCheckBox, QDateEdit, QLineEdit]] = {}
        grid = QGridLayout()
        for column, heading in enumerate(("", "Last date in Xero", "Nothing in Xero yet",
                                           "Export from", "Xero's balance then")):
            grid.addWidget(QLabel(f"<b>{heading}</b>"), 0, column)
        for row, currency in enumerate(currencies, start=1):
            date = date_edit(default, today=today)
            nothing = QCheckBox()
            start = date_edit(default + dt.timedelta(days=1), today=today)
            start.setEnabled(False)
            balance = QLineEdit()
            balance.setPlaceholderText("recommended")
            nothing.toggled.connect(lambda on, d=date, s=start, b=balance: (
                d.setEnabled(not on), s.setEnabled(on), b.setEnabled(not on)))
            for column, widget in enumerate((QLabel(currency), date, nothing, start, balance)):
                grid.addWidget(widget, row, column)
            self._rows[currency] = (date, nothing, start, balance)
        same = date_edit(default, today=today)
        apply = QPushButton("Set every date")
        apply.clicked.connect(lambda: [d.setDate(same.date()) for d, *_ in self._rows.values()])
        all_row = QHBoxLayout()
        all_row.addWidget(QLabel("One date for all:"))
        all_row.addWidget(same)
        all_row.addWidget(apply)
        all_row.addStretch(1)
        self.error = _error()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(_hint(
            "Exporting starts the day after the last date already in Xero, per currency. "
            + texts.XERO_BALANCE_HINT))
        layout.addLayout(all_row)
        layout.addLayout(grid)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        self.dates: dict[str, dt.date | None] = {}
        self.balances: dict[str, Decimal] = {}

    def _check(self) -> None:
        dates, balances = {}, {}
        for currency, (date, nothing, start, balance) in self._rows.items():
            if nothing.isChecked():
                dates[currency] = start.date().toPython() - dt.timedelta(days=1)
                continue
            dates[currency] = date.date().toPython()
            text = balance.text().strip().replace(",", "")
            if text:
                try:
                    balances[currency] = Decimal(text)
                except InvalidOperation:
                    self.error.setText(f"{currency}: Xero's balance is a number, such as "
                                       "-1234.56, or blank.")
                    self.error.show()
                    return
        self.dates, self.balances = dates, balances
        self.accept()


class DateDialog(QDialog):
    """One date: where a first fetch starts, for an account younger than a year."""

    def __init__(self, parent: QWidget | None, title: str, note: str, day: dt.date,
                 maximum: dt.date, today: dt.date | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.edit = date_edit(day, maximum=maximum, today=today)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(_hint(note))
        layout.addWidget(self.edit)
        layout.addWidget(buttons)

    @property
    def day(self) -> dt.date:
        return self.edit.date().toPython()


class RangeDialog(QDialog):
    """Two dates inside the stored data: a custom export range, or days to re-fetch."""

    def __init__(self, parent: QWidget | None, title: str, note: str, start: dt.date,
                 end: dt.date, minimum: dt.date, maximum: dt.date, ok: str,
                 today: dt.date | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.start_edit = date_edit(start, minimum, maximum, today)
        self.end_edit = date_edit(end, minimum, maximum, today)
        form = QFormLayout()
        form.addRow(_hint(note))
        form.addRow("From:", self.start_edit)
        form.addRow("To:", self.end_edit)
        self.error = _error()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)

    @property
    def start(self) -> dt.date:
        return self.start_edit.date().toPython()

    @property
    def end(self) -> dt.date:
        return self.end_edit.date().toPython()

    def _check(self) -> None:
        if self.end < self.start:
            self.error.setText("The range ends before it starts.")
            self.error.show()
            return
        self.accept()


class RefetchDialog(QDialog):
    """What a re-fetch found changed at IBKR: kept or discarded (D66)."""

    def __init__(self, parent: QWidget | None, refetched: Refetched) -> None:
        super().__init__(parent)
        self.setWindowTitle("Re-fetched")
        view = QTextBrowser()
        view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        view.setPlainText("\n".join(refetch_lines(refetched)))
        buttons = QDialogButtonBox()
        keep = buttons.addButton("Keep", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Discard", QDialogButtonBox.ButtonRole.RejectRole)
        keep.setEnabled(refetched.changed and not refetched.breaks)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        if refetched.breaks:
            error = QLabel("It does not join the stored data, so it cannot be kept:\n"
                           + "\n".join(refetched.breaks))
            error.setWordWrap(True)
            error.setStyleSheet(ERROR_STYLE)
            layout.addWidget(error)
        layout.addWidget(view)
        layout.addWidget(buttons)
        self.resize(720, 420)


def refetch_lines(refetched: Refetched) -> list[str]:
    if not refetched.changed:
        return ["Nothing has changed at IBKR."]
    lines = []
    for period in refetched.periods:
        if not (period.changes or period.cash):
            lines.append(f"{period.start} to {period.end}: unchanged")
            continue
        lines.append(f"{period.start} to {period.end}:")
        for change in period.changes:
            lines.append(f"  {change_text(change)}")
        lines += [f"  {item}" for item in period.cash]
    return lines


def change_text(change) -> str:
    def text(line):
        return f"{line.date} {fmt_number(line.amount)} {line.description}"

    if change.kind == "added":
        body = f"added   {change.currency} {text(change.new)}"
    elif change.kind == "removed":
        body = f"removed {change.currency} {text(change.old)}"
    else:
        body = f"changed {change.currency} {text(change.old)} -> {text(change.new)}"
    return body + (" (exported)" if change.exported else "")
