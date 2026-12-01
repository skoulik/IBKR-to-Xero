"""The window over the store: each flow on a temporary store and a fake Flex Web Service,
the dialogs answered by stand-ins (plan 2026-12-01, tests of the window).

Skipped without PySide6 or pytest-qt, and where DuckDB lacks our build (D65). Runs
headless on the offscreen Qt platform.

Implements: AD-145, AD-146, AD-147, AD-148
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
from decimal import Decimal
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt.plugin")

from PySide6.QtWidgets import QInputDialog, QMessageBox  # noqa: E402

from ibkr_to_xero import vault  # noqa: E402
from ibkr_to_xero.gui import account_page, window  # noqa: E402
from ibkr_to_xero.gui.account_page import AccountPage  # noqa: E402
from ibkr_to_xero.gui.dialogs import PasswordPanel  # noqa: E402
from ibkr_to_xero.operations import Operations  # noqa: E402
from ibkr_to_xero.store import Store  # noqa: E402

from .flex_fake import Event, FakeFlex  # noqa: E402
from .test_database import _httpfs_linked  # noqa: E402

pytestmark = pytest.mark.skipif(
    not _httpfs_linked(),
    reason="this DuckDB has no httpfs linked in (PyPI's?): the store needs our build",
)

D = dt.date
CHEAP = vault.Cost(n=2**4, r=8, p=1)
TODAY = dt.datetime(2026, 12, 2, 1, 0, tzinfo=dt.timezone.utc)  # 1 December evening in NY


@pytest.fixture(autouse=True)
def _cheap(memory_keyring, monkeypatch):
    monkeypatch.setattr(window, "STORE_COST", CHEAP)
    return memory_keyring


@pytest.fixture
def fake():
    flex = FakeFlex(closed=D(2026, 11, 30))
    flex.fee_every_weekday(D(2025, 1, 1), D(2026, 12, 31))
    flex.events += [Event(f"M{n}", D(2026, 11, 2 + n), Decimal("12.345"), kind="mtm")
                    for n in range(3)]
    return flex


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "store"


@pytest.fixture
def fetched(folder, fake, tmp_path):
    """A store with one account, fetched, Xero holding everything to 31 October."""
    store = Store.create(folder, "pw", cost=CHEAP)
    store.set_remembered(True)
    ledger = store.add_ledger("My IBKR")
    ledger.save_settings(dataclasses.replace(ledger.settings(), flex_token="TOKEN",
                                             flex_query_id="1234"))
    ops = Operations(store, ledger, client_factory=fake, now=lambda: TODAY,
                     exports_root=tmp_path / "exports")
    ops.fetch()
    ops.set_xero_dates({"USD": D(2026, 10, 31)})
    return store


@pytest.fixture
def make(qtbot, folder, fake, tmp_path):
    def make():
        win = window.MainWindow(folder, client_factory=fake, now=lambda: TODAY,
                                exports_root=tmp_path / "exports")
        qtbot.addWidget(win)
        return win
    return make


def _settle(qtbot, page: AccountPage) -> None:
    qtbot.waitUntil(lambda: not page.busy and page.state is not None, timeout=20000)


def _titles(win) -> list[str]:
    return [win.tabs.tabText(i) for i in range(win.tabs.count())]


# --- The window -------------------------------------------------------------------------


def test_without_a_store_the_window_is_the_conversion(make):
    win = make()
    assert _titles(win) == ["Convert a statement", "+"]
    assert win.tabs.currentWidget() is win.convert_page
    assert not win._password_action.isEnabled()


def test_a_locked_store_shows_the_password_in_place_of_the_accounts(make, folder, qtbot):
    Store.create(folder, "pw", cost=CHEAP).add_ledger("My IBKR")
    win = make()
    assert _titles(win) == ["Accounts", "Convert a statement", "+"]
    panel = win.tabs.widget(0)
    assert isinstance(panel, PasswordPanel)
    panel.unlock.emit("wrong", False)
    assert "wrong" in panel.error.text()
    panel.unlock.emit("pw", False)
    assert _titles(win) == ["My IBKR", "Convert a statement", "+"]
    _settle(qtbot, win.pages()[0])


def test_adding_an_account_makes_the_store_fetches_and_asks_the_xero_dates(
        make, folder, monkeypatch, qtbot):
    answers = SimpleNamespace(
        name=SimpleNamespace(text=lambda: "My IBKR"), query=SimpleNamespace(text=lambda: "1234"),
        token=SimpleNamespace(text=lambda: "TOKEN"),
        granularity=SimpleNamespace(currentText=lambda: "monthly"),
        password=SimpleNamespace(text=lambda: "pw"), remember=SimpleNamespace(isChecked=lambda: True),
        exec=lambda: 1)
    monkeypatch.setattr(window, "AddAccountDialog", lambda *a, **k: answers)
    dates = SimpleNamespace(exec=lambda: 1, dates={"USD": D(2026, 10, 31)},
                            balances={"USD": Decimal("1")})
    monkeypatch.setattr(account_page, "XeroDatesDialog", lambda *a, **k: dates)
    win = make()
    win.add_account()
    assert (folder / "store.key").exists() and win.store.remembered
    page = win.pages()[0]
    qtbot.waitUntil(lambda: page.state is not None and page.state.status.first is not None
                    and not page.busy, timeout=20000)
    assert page.state.status.exported_through == {"USD": D(2026, 10, 31)}
    assert "differs from IBKR's" in page.results.toPlainText()  # the balance given, checked


# --- An account's tab -------------------------------------------------------------------


def test_a_click_exports_the_newest_period(fetched, make, qtbot, tmp_path):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    assert (page.stored_value.text(), page.available_value.text()) == (
        "2025-12-01 to 2026-11-30", "to 2026-11-30 · up to date")
    assert page.fetched_value.text() != "never"
    assert (page.frequency_value.text(), page.exported_value.text(), page.next_value.text()) == (
        "monthly", "to 2026-10-31", "2026-11-01 to 2026-11-30 · ready")
    assert page.table.columnCount() == 2  # the cash alone: no second date beside it
    page.export()
    qtbot.waitUntil(lambda: not page.busy and page.open_folder.isVisibleTo(page), timeout=20000)
    text = page.results.toPlainText()
    assert "reported from 2026-11-01 to 2026-11-30" in text
    (folder,) = (tmp_path / "exports" / "My IBKR").iterdir()
    rows = (folder / "My IBKR USD.csv").read_text(encoding="utf-8").splitlines()
    assert sum(1 for row in rows if ",MTM," in row) == 1  # summed (D74)
    _settle(qtbot, page)
    assert page.state.status.exported_through == {"USD": D(2026, 11, 30)}
    assert page.exported_value.text() == "to 2026-11-30"
    assert page.next_value.text() == "2026-12-01 to 2026-12-31 · not ready at IBKR"


def test_an_exported_period_is_asked_about_before_going_again(fetched, make, qtbot, monkeypatch,
                                                              tmp_path):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    october = next(p for p in page.state.periods if p.label == "October 2026")
    assert october.exported
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    page._export_period(october)
    assert not (tmp_path / "exports").exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    page._export_period(october)
    qtbot.waitUntil(lambda: (tmp_path / "exports").exists() and not page.busy, timeout=20000)
    assert "repeats an export for USD" in page.results.toPlainText()


def test_the_export_menu_lists_periods_newest_first_and_a_custom_range(fetched, make, qtbot):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    labels = [a.text() for a in page.export_menu.actions()]
    assert labels[0] == "November 2026"
    assert labels[1] == "October 2026  (exported)"
    assert "2025" in labels and labels[-1] == "Custom range…"


def test_a_refetch_is_shown_and_kept(fetched, make, qtbot, monkeypatch, fake):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    next(e for e in fake.events if e.date == D(2026, 11, 3) and e.kind == "fee").amount = (
        Decimal("-2"))
    monkeypatch.setattr(account_page, "RangeDialog", lambda *a, **k: SimpleNamespace(
        exec=lambda: 1, start=D(2025, 12, 1), end=D(2026, 11, 30)))
    kept = []
    monkeypatch.setattr(account_page, "RefetchDialog",
                        lambda parent, refetched: kept.append(refetched) or SimpleNamespace(
                            exec=lambda: 1))
    page.refetch_range()
    qtbot.waitUntil(lambda: "Kept." in page.results.toPlainText() and not page.busy,
                    timeout=20000)
    (refetched,) = kept
    assert refetched.changed and not refetched.breaks


def test_the_balance_follows_the_date_picked(fetched, make, qtbot):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    before = page.table.item(0, 1).text()
    page.balance_day.setDate(page.balance_day.date().addDays(-10))  # no button: it follows
    qtbot.waitUntil(lambda: not page.busy and page.state.balance.day == D(2026, 11, 20),
                    timeout=20000)
    assert page.table.item(0, 1).text() != before


def test_progress_shows_in_the_status_bar(fetched, make, qtbot):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    page.fetch()
    assert win.progress.isVisibleTo(win)
    assert win.status_text.text().startswith("My IBKR: Fetching from IBKR")
    _settle(qtbot, page)
    assert not win.progress.isVisibleTo(win) and win.status_text.text() == ""


def test_the_buttons_themselves(fetched, make, qtbot, tmp_path):
    """Pressed, not called: Qt hands a slot the button's "checked" flag, which once reached
    fetch() as a start date (found by Sergei in the demo, 2026-12-01)."""
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    page.fetch_button.click()
    qtbot.waitUntil(lambda: not page.busy and "Up to date" in page.results.toPlainText(),
                    timeout=20000)
    _settle(qtbot, page)
    page.export_button.click()
    qtbot.waitUntil(lambda: not page.busy and (tmp_path / "exports").exists(), timeout=20000)
    assert "reported from 2026-11-01 to 2026-11-30" in page.results.toPlainText()


def test_closing_waits_for_a_quick_operation_and_asks_about_a_fetch(fetched, make, qtbot,
                                                                     monkeypatch):
    win = make()
    win.show()
    page = win.pages()[0]
    _settle(qtbot, page)
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **_: asked.append(a) or QMessageBox.StandardButton.No)
    page.refresh()  # seconds: closing waits, asking nothing
    win.close()
    assert win.isVisible() and not asked
    qtbot.waitUntil(lambda: not win.isVisible(), timeout=20000)
    win.show()
    _settle(qtbot, page)
    page.fetch()  # IBKR may take minutes: closing asks, and No keeps it open
    win.close()
    assert win.isVisible() and len(asked) == 1
    _settle(qtbot, page)


def test_one_operation_at_a_time_in_the_window(fetched, make, qtbot):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    page.fetch()
    assert not page.fetch_button.isEnabled() and not win.store_button.isEnabled()
    assert not page.run(lambda: None, lambda _: None, what="another")
    _settle(qtbot, page)
    assert page.fetch_button.isEnabled()


def test_renaming_and_removing_an_account(fetched, make, qtbot, monkeypatch):
    win = make()
    _settle(qtbot, win.pages()[0])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("Main", True))
    win.rename_account(win.pages()[0])
    assert _titles(win)[0] == "Main"
    _settle(qtbot, win.pages()[0])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("nope", True))
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    win.remove_account(win.pages()[0])
    assert _titles(win)[0] == "Main"
    _settle(qtbot, win.pages()[0])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("main", True))
    win.remove_account(win.pages()[0])
    assert _titles(win) == ["Convert a statement", "+"]


def test_a_failure_shows_in_red_with_what_was_not_kept(fetched, make, qtbot, fake):
    win = make()
    page = win.pages()[0]
    _settle(qtbot, page)
    fake.closed = D(2026, 12, 1)
    fake.account = "U9999999"  # the query now reports another IB account
    page._window._now = lambda: TODAY + dt.timedelta(days=1)
    page.fetch()
    qtbot.waitUntil(lambda: not page.busy and "U9999999" in page.results.toPlainText(),
                    timeout=20000)
    assert "Nothing more was kept." in page.results.toPlainText()
    assert "d32f2f" in page.results.styleSheet()
