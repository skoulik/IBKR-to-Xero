"""operations.py: fetching into the store, exporting, and the answers between, against
a fake Flex Web Service (tests/flex_fake.py). Needs our DuckDB build, as the database's
tests do: on PyPI's (CI's Linux job) every test here skips (plan D65).

Implements: AD-120, AD-121, AD-122, AD-123, AD-124, AD-125, AD-126, AD-127, AD-128, AD-130
"""

from __future__ import annotations

import csv
import dataclasses
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

import pytest

from ibkr_to_xero import operations as ops_module
from ibkr_to_xero import parse_statement, vault
from ibkr_to_xero.convert import convert
from ibkr_to_xero.flex_client import FlexNotAvailable
from ibkr_to_xero.reconcile import reconcile
from ibkr_to_xero.operations import (
    CurrenciesUnanswered,
    DoesNotJoin,
    NotAvailable,
    NothingStored,
    NotSetUp,
    Operations,
    OutsideStoredRange,
    WrongAccount,
)
from ibkr_to_xero.store import Store

from .conftest import EXAMPLES
from .flex_fake import Event, FakeFlex
from .test_database import _httpfs_linked

pytestmark = pytest.mark.skipif(
    not _httpfs_linked(),
    reason="this DuckDB has no httpfs linked in (PyPI's?): the store needs our build",
)

CHEAP = vault.Cost(n=2**4, r=8, p=1)
D = dt.date
# Saturday 21 November 2026, 02:49 UTC: 21:49 on the Friday in New York (plan I3).
SATURDAY = dt.datetime(2026, 11, 21, 2, 49, tzinfo=dt.timezone.utc)
THURSDAY = D(2026, 11, 19)
YEAR_BEFORE = D(2025, 11, 20)


@pytest.fixture(autouse=True)
def _no_real_credential_store(memory_keyring):
    return memory_keyring


@pytest.fixture
def store(tmp_path):
    return Store.create(tmp_path / "store", "pw", cost=CHEAP)


@pytest.fixture
def fake():
    flex = FakeFlex(closed=THURSDAY)
    flex.fee_every_weekday(D(2024, 1, 1), D(2026, 12, 31))
    return flex


class Clock:
    def __init__(self, when):
        self.when = when

    def __call__(self):
        return self.when


@pytest.fixture
def clock():
    return Clock(SATURDAY)


@pytest.fixture
def ops(store, fake, clock, tmp_path):
    ledger = store.add_ledger("My IBKR")
    ledger.save_settings(dataclasses.replace(ledger.settings(), flex_token="TOKEN",
                                             flex_query_id="1234"))
    return Operations(store, ledger, client_factory=fake, now=clock,
                      exports_root=tmp_path / "Documents" / "IBKR to Xero")


def _rows(path):
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))[1:]


# --- Fetching ---------------------------------------------------------------------------


def test_the_last_closed_day_is_yesterday_in_new_york(ops, clock):
    assert ops.last_closed() == THURSDAY
    clock.when = dt.datetime(2026, 11, 21, 6, 0, tzinfo=dt.timezone.utc)  # 01:00 Saturday in NY
    assert ops.last_closed() == D(2026, 11, 20)


def test_the_first_fetch_takes_the_last_365_days(ops, fake, store):
    result = ops.fetch()
    assert fake.requests == [(YEAR_BEFORE, THURSDAY)]
    assert result.added == [(YEAR_BEFORE, THURSDAY)]
    assert (result.through, result.to_ask) == (THURSDAY, ["USD"])
    assert ops.ledger.settings().accounts == {"U0000000": "USD"}
    assert store.ledgers()[0].accounts == ("U0000000",)
    assert len(ops.ledger.originals()) == 1


def test_a_catch_up_steps_back_to_the_last_day_ibkr_has_closed(ops, fake, clock):
    ops.fetch()
    clock.when = dt.datetime(2026, 11, 23, 10, 0, tzinfo=dt.timezone.utc)  # Monday morning NY
    fake.closed = D(2026, 11, 20)  # Friday closed; the weekend "not yet"
    fake.requests.clear()
    result = ops.fetch()
    assert fake.requests == [
        (D(2026, 11, 20), D(2026, 11, 22)), (D(2026, 11, 20), D(2026, 11, 21)),
        (D(2026, 11, 20), D(2026, 11, 20)),
    ]
    assert result.added == [(D(2026, 11, 20), D(2026, 11, 20))]


def test_nothing_closed_since_the_stored_end_is_up_to_date(ops, fake, clock):
    ops.fetch()
    fake.requests.clear()
    assert ops.fetch().up_to_date and fake.requests == []  # yesterday in NY is stored already
    clock.when = dt.datetime(2026, 11, 23, 3, 0, tzinfo=dt.timezone.utc)  # Sunday evening NY
    result = ops.fetch()
    assert result.up_to_date and result.through == THURSDAY
    assert fake.requests == [(D(2026, 11, 20), D(2026, 11, 21)), (D(2026, 11, 20), D(2026, 11, 20))]


def test_a_weekend_joins_the_period_after_it(ops, fake, clock):
    fake.closed = D(2026, 11, 20)
    clock.when = dt.datetime(2026, 11, 21, 10, 0, tzinfo=dt.timezone.utc)  # Friday closed
    ops.fetch()
    clock.when = dt.datetime(2026, 11, 23, 3, 0, tzinfo=dt.timezone.utc)
    fake.closed = D(2026, 11, 22)
    assert ops.fetch().up_to_date  # Saturday alone holds no business day
    clock.when = dt.datetime(2026, 11, 25, 3, 0, tzinfo=dt.timezone.utc)
    fake.closed = D(2026, 11, 23)
    assert ops.fetch().added == [(D(2026, 11, 21), D(2026, 11, 23))]


def test_a_long_absence_is_caught_up_a_year_at_a_time(ops, fake, clock):
    fake.closed = D(2025, 6, 30)
    clock.when = dt.datetime(2025, 7, 1, 12, tzinfo=dt.timezone.utc)
    ops.fetch()
    fake.closed, clock.when = THURSDAY, SATURDAY
    result = ops.fetch()
    assert result.added == [(D(2025, 7, 1), D(2026, 6, 30)), (D(2026, 7, 1), THURSDAY)]


def test_a_report_that_does_not_join_by_cash_is_not_kept(ops, fake, clock):
    ops.fetch()
    fake.events[10].amount = Decimal("-9")  # IBKR changed a day already stored
    fake.closed = D(2026, 11, 20)
    clock.when = dt.datetime(2026, 11, 21, 10, tzinfo=dt.timezone.utc)
    with pytest.raises(DoesNotJoin, match=r"2026-11-19 and 2026-11-20: USD ends at .*re-fetch"):
        ops.fetch()
    assert len(ops.ledger.originals()) == 1


def test_a_report_of_another_ib_account_is_refused(ops, fake, clock):
    ops.fetch()
    fake.account = "U9999999"
    fake.closed = D(2026, 11, 20)
    clock.when = dt.datetime(2026, 11, 21, 10, tzinfo=dt.timezone.utc)
    with pytest.raises(WrongAccount, match="U9999999.*U0000000"):
        ops.fetch()


def test_an_account_younger_than_a_year_starts_later(ops, fake):
    fake.funded = D(2026, 6, 1)
    with pytest.raises(NotAvailable, match="start later"):
        ops.fetch()
    assert ops.fetch(start=D(2026, 6, 1)).added == [(D(2026, 6, 1), THURSDAY)]
    with pytest.raises(ops_module.OperationError, match="first fetch only"):
        ops.fetch(start=D(2026, 6, 1))


def test_without_a_token_nothing_is_fetched(ops):
    ops.ledger.save_settings(dataclasses.replace(ops.ledger.settings(), flex_token=""))
    with pytest.raises(NotSetUp):
        ops.fetch()


def test_a_report_the_database_refuses_is_taken_out_again(ops, fake, clock):
    ops.fetch()
    fake.events.append(Event("20261119", D(2026, 11, 20), Decimal("-1")))  # a stored ID again
    fake.closed = D(2026, 11, 20)
    clock.when = dt.datetime(2026, 11, 21, 10, tzinfo=dt.timezone.utc)
    with pytest.raises(Exception, match="repeats a transaction"):
        ops.fetch()
    assert len(ops.ledger.originals()) == 1


# --- The first run's questions (D12, D13) ----------------------------------------------


def test_fetching_back_to_the_earliest_xero_date(ops, fake):
    ops.fetch()
    ops.set_xero_dates({"USD": D(2024, 6, 30)})
    fake.requests.clear()
    result = ops.fetch_back()
    assert fake.requests == [(D(2024, 11, 20), D(2025, 11, 19)), (D(2024, 7, 1), D(2024, 11, 19))]
    assert result.added == [(D(2024, 7, 1), D(2024, 11, 19)), (D(2024, 11, 20), D(2025, 11, 19))]
    assert ops.status().first == D(2024, 7, 1)
    fake.requests.clear()
    assert ops.fetch_back().added == [] and fake.requests == []


def test_nothing_in_xero_needs_no_fetching_back(ops, fake):
    ops.fetch()
    ops.set_xero_dates({"USD": None})
    assert ops.fetch_back().added == []
    assert ops.status().to_ask == []


def test_a_currency_found_going_back_is_asked_about(ops, fake):
    fake.events.append(Event("AUD1", D(2025, 3, 3), Decimal("-2"), currency="AUD"))
    ops.fetch()  # the AUD balance is in the last year's Cash Report too
    assert ops.status().to_ask == ["AUD", "USD"]
    ops.set_xero_dates({"USD": D(2025, 1, 31), "AUD": None})
    assert ops.fetch_back().to_ask == []


# --- Exporting (D70-D74) -----------------------------------------------------------------


def _flexible(ops):
    ops.ledger.save_settings(dataclasses.replace(ops.ledger.settings(), granularity="flexible"))


def _cents(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _total(path):
    return sum((Decimal(row[1]) for row in _rows(path)), Decimal(0))


def test_an_export_writes_files_named_for_the_account_and_moves_the_last_date(ops, tmp_path):
    ops.fetch()
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    exported = ops.export()
    folder = tmp_path / "Documents" / "IBKR to Xero" / "My IBKR"
    assert exported.folder.parent == folder
    assert exported.folder.name.endswith(" 2026-11-14 to 2026-11-19")
    (file,) = exported.files
    assert file.path.name == "My IBKR USD.csv"
    assert [row[0] for row in _rows(file.path)] == [
        "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19"]
    assert (exported.folder / "ibkr2xero_report.txt").read_text(encoding="utf-8") == exported.report
    assert "My IBKR USD.csv: 4 transactions reported 2026-11-14 to 2026-11-19" in exported.report
    assert (exported.moved, exported.not_moved, exported.repeated) == (["USD"], [], [])
    assert ops.ledger.settings().exported_through == {"USD": D(2026, 11, 19)}
    again = ops.export()
    assert again.files == [] and again.folder is None and "Nothing to export" in again.report


def test_an_export_repeated_gives_the_same_files_and_leaves_the_last_date(ops):
    ops.fetch()
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    first = ops.export()
    repeat = ops.export(D(2026, 11, 14), D(2026, 11, 19))
    assert repeat.folder.name == first.folder.name + " 2"
    assert _rows(repeat.files[0].path) == _rows(first.files[0].path)
    assert repeat.repeated == ["USD"] and "repeats an export for USD" in repeat.report
    assert ops.ledger.settings().exported_through == {"USD": D(2026, 11, 19)}


def test_a_range_starting_after_the_next_day_leaves_the_last_date(ops):
    ops.fetch()
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    exported = ops.export(D(2026, 11, 17), D(2026, 11, 19))
    assert exported.not_moved == ["USD"] and exported.moved == []
    assert ops.ledger.settings().exported_through == {"USD": D(2026, 11, 13)}


def test_a_backdated_line_lands_in_the_next_export_dated_as_it_is(ops, fake):
    fake.events += [
        Event("LATE", D(2026, 11, 2), Decimal("-3"), report_date=D(2026, 11, 17)),
        Event("EARLY", D(2026, 11, 18), Decimal("-4"), report_date=D(2026, 11, 12)),
    ]
    ops.fetch()
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    exported = ops.export()
    rows = _rows(exported.files[0].path)
    assert ["2026-11-02", "-3", "Interactive Brokers", "FEE LATE"] in [row[:4] for row in rows]
    assert not [row for row in rows if row[3] == "FEE EARLY"]  # reported before: exported then
    assert any("FEE LATE: reported 2026-11-17, reported after 2026-11-13" in item
               for item in exported.to_check)
    assert any("FEE EARLY: reported 2026-11-12, dated after 2026-11-13" in item
               for item in exported.to_check)


def test_an_export_needs_every_currency_answered(ops):
    ops.fetch()
    with pytest.raises(CurrenciesUnanswered, match="USD"):
        ops.export()


def test_an_export_before_any_fetch_is_refused(ops):
    with pytest.raises(NothingStored):
        ops.export()


def test_an_export_starting_before_the_stored_data_is_refused(ops):
    ops.fetch()
    ops.set_xero_dates({"USD": D(2024, 6, 30)})  # not fetched back to it yet
    with pytest.raises(OutsideStoredRange, match="fetch back"):
        ops.export()
    with pytest.raises(OutsideStoredRange, match="ends on 2026-11-19"):
        ops.export(D(2026, 11, 1), D(2026, 11, 20))


def test_zero_amount_lines_can_be_left_out(ops, fake):
    fake.events.append(Event("Z1", D(2026, 11, 18), Decimal(0)))
    ops.fetch()
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    exported = ops.export(skip_zero=True)
    assert len(_rows(exported.files[0].path)) == 4
    assert "1 zero-amount skipped" in exported.files[0].summary


def test_monthly_exports_whole_months_newest_first(ops):
    ops.fetch()  # 2025-11-20 to 2026-11-19, monthly by default
    ops.set_xero_dates({"USD": D(2026, 9, 30)})
    periods = ops.export_periods()
    assert [(p.start, p.end, p.exported) for p in periods[:2]] == [
        (D(2026, 10, 1), D(2026, 10, 31), False), (D(2026, 9, 1), D(2026, 9, 30), True)]
    assert periods[-1].start == D(2025, 12, 1)  # whole months inside the stored data only
    assert periods[0].label == "October 2026"
    exported = ops.export()
    rows = _rows(exported.files[0].path)
    assert (rows[0][0], rows[-1][0]) == ("2026-10-01", "2026-10-30")
    assert ops.ledger.settings().exported_through == {"USD": D(2026, 10, 31)}
    nothing = ops.export()
    assert nothing.files == [] and "2026-11-01 to 2026-11-30, is not ready at IBKR" in nothing.report
    assert ops.status().next_period == (D(2026, 11, 1), D(2026, 11, 30))


def test_two_months_behind_go_together_or_one_at_a_time(ops):
    ops.fetch()
    ops.set_xero_dates({"USD": D(2026, 8, 31)})
    september = ops.export(end=D(2026, 9, 30))  # the menu's older entry
    assert {row[0][:7] for row in _rows(september.files[0].path)} == {"2026-09"}
    october = ops.export()
    assert {row[0][:7] for row in _rows(october.files[0].path)} == {"2026-10"}
    ops.set_xero_dates({"USD": D(2026, 8, 31)})
    both = ops.export()  # a click while two months behind
    assert {row[0][:7] for row in _rows(both.files[0].path)} == {"2026-09", "2026-10"}


def test_weekly_exports_monday_to_sunday(ops):
    ops.fetch()
    ops.ledger.save_settings(dataclasses.replace(ops.ledger.settings(), granularity="weekly"))
    ops.set_xero_dates({"USD": D(2026, 11, 1)})
    (newest, *_), = [ops.export_periods()]
    assert (newest.start, newest.end, newest.label) == (
        D(2026, 11, 9), D(2026, 11, 15), "week of 2026-11-09 to 2026-11-15")
    rows = _rows(ops.export().files[0].path)
    assert (rows[0][0], rows[-1][0]) == ("2026-11-02", "2026-11-13")
    assert ops.status().next_period == (D(2026, 11, 16), D(2026, 11, 22))


def test_flexible_has_no_periods(ops):
    ops.fetch()
    _flexible(ops)
    assert ops.export_periods() == [] and ops.status().next_period is None


def test_mtm_is_one_line_per_export_and_rounding_keeps_xero_at_ibkrs_cash(ops, fake):
    for n, day in enumerate((D(2026, 11, 16), D(2026, 11, 17), D(2026, 11, 18))):
        fake.events.append(Event(f"M{n}", day, Decimal("12.345"), kind="mtm"))
        fake.events.append(Event(f"F{n}", day, Decimal("-1.005")))
    ops.fetch()
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    start = ops.balance(D(2026, 11, 13)).cash["USD"]
    first = ops.export(end=D(2026, 11, 17))
    second = ops.export()
    for exported, (begin, end) in ((first, (D(2026, 11, 13), D(2026, 11, 17))),
                                   (second, (D(2026, 11, 17), D(2026, 11, 19)))):
        rows = _rows(exported.files[0].path)
        (mtm,) = [row for row in rows if row[4] == "MTM"]
        assert (mtm[0], mtm[3]) == (str(end), "Cash Settling MTM (futures)")
        cash = ops.balance(end).cash["USD"] , ops.balance(begin).cash["USD"]
        assert _total(exported.files[0].path) == _cents(cash[0]) - _cents(cash[1])
    assert any(row[4] == "ROUNDING" for e in (first, second) for row in _rows(e.files[0].path))
    end = ops.balance().cash["USD"]
    both = _total(first.files[0].path) + _total(second.files[0].path)
    assert both == _cents(end) - _cents(start)


def test_the_balance_at_a_day(ops, fake):
    fake.events.append(Event("LATE", D(2026, 11, 2), Decimal("-3"), report_date=D(2026, 11, 17)))
    ops.fetch()
    balance = ops.balance()
    assert balance.day == THURSDAY
    reported = [e for e in fake.events if e.reported <= THURSDAY]
    assert balance.cash == {"USD": Decimal(1000) + sum(e.amount for e in reported)}
    middle = ops.balance(D(2026, 11, 10))
    (late,) = middle.either_side["USD"]
    assert (late.key, late.report_date) == ("U0000000:C:LATE", D(2026, 11, 17))
    for outside in (D(2025, 11, 18), D(2026, 11, 20)):
        with pytest.raises(OutsideStoredRange):
            ops.balance(outside)


def test_xero_balances_given_are_checked_against_ibkr(ops):
    ops.fetch()
    cash = ops.balance(D(2026, 11, 13)).cash["USD"]
    ops.set_xero_dates({"USD": D(2026, 11, 13)}, {"USD": _cents(cash)})
    (check,) = ops.check_xero_balances()
    assert check.matches and check.ibkr == cash
    ops.set_xero_dates({"USD": D(2026, 11, 13)}, {"USD": _cents(cash) + 1})
    assert not ops.check_xero_balances()[0].matches
    ops.set_xero_dates({"USD": D(2026, 11, 13)})  # a date without a balance forgets it
    assert ops.check_xero_balances() == []
    with pytest.raises(ValueError, match="needs its date"):
        ops.set_xero_dates({"USD": None}, {"USD": Decimal(1)})


# --- Re-fetching (D66, D69) -------------------------------------------------------------


def _daily(ops, fake, clock, last):
    """Catch up one business day at a time to `last`, as a user fetching daily would."""
    day = fake.closed
    while day < last:
        day += dt.timedelta(days=1)
        fake.closed = day
        clock.when = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(12),
                                         tzinfo=dt.timezone.utc)
        ops.fetch()


def test_a_re_fetch_repeats_the_stored_periods_and_says_what_changed(ops, fake, clock):
    ops.fetch()
    _daily(ops, fake, clock, D(2026, 11, 27))
    _flexible(ops)
    ops.set_xero_dates({"USD": D(2026, 11, 13)})
    ops.export()
    changed = next(e for e in fake.events if e.date == D(2026, 11, 24))
    changed.amount = Decimal("-2")
    fake.requests.clear()
    refetched = ops.refetch(D(2026, 11, 24), D(2026, 11, 27))
    assert fake.requests == [(D(2026, 11, 24), D(2026, 11, 24)), (D(2026, 11, 25), D(2026, 11, 25)),
                             (D(2026, 11, 26), D(2026, 11, 26)), (D(2026, 11, 27), D(2026, 11, 27))]
    first = refetched.periods[0]
    (change,) = first.changes
    assert (change.kind, change.old.amount, change.new.amount, change.exported) == (
        "changed", Decimal("-1.5"), Decimal("-2"), "exported")
    (moved,) = first.cash
    assert moved.startswith("Ending Cash: USD was ")
    assert all(p.cash and not p.changes for p in refetched.periods[1:])  # later cash moves too
    assert refetched.breaks == []
    ops.keep(refetched)
    again = ops.export(D(2026, 11, 24), D(2026, 11, 24)).files[0].path
    assert _rows(again)[0][1] == "-2"


def test_a_re_fetch_that_leaves_a_break_cannot_be_kept(ops, fake, clock):
    ops.fetch()
    _daily(ops, fake, clock, D(2026, 11, 27))
    next(e for e in fake.events if e.date == D(2026, 11, 24)).amount = Decimal("-2")
    refetched = ops.refetch(D(2026, 11, 24), D(2026, 11, 24))
    (gap,) = refetched.breaks
    assert gap.startswith("at 2026-11-24: USD ends at") and "widen the re-fetch to end after" in gap
    with pytest.raises(DoesNotJoin):
        ops.keep(refetched)


def test_a_re_fetch_takes_whole_periods_and_stays_inside_the_stored_data(ops, fake):
    ops.fetch()
    fake.requests.clear()
    refetched = ops.refetch(D(2026, 3, 1), D(2026, 3, 14))
    assert fake.requests == [(YEAR_BEFORE, THURSDAY)]
    assert not refetched.changed
    with pytest.raises(OutsideStoredRange, match="2025-11-20 to 2026-11-19"):
        ops.refetch(D(2026, 11, 1), D(2026, 11, 20))


# --- The real reports ---------------------------------------------------------------------


def _real(names):
    folder = EXAMPLES / "flex"
    found = {}
    for name in names:
        paths = sorted(folder.glob(f"flex_{name}_*.xml")) if folder.is_dir() else []
        if paths:
            found[name] = paths[-1]
    return found if len(found) == len(names) else None


_MONTHS = ("20260501_20260531", "20260601_20260630")
_YEAR_AND_JUNE = ("20250701_20260630", "20260601_20260630")


class RealFlex:
    """Serves the real reports in examples/flex for their exact ranges."""

    def __init__(self, reports):
        self.reports = {
            (D(int(k[:4]), int(k[4:6]), int(k[6:8])), D(int(k[9:13]), int(k[13:15]), int(k[15:17]))): p
            for k, p in reports.items()
        }

    def __call__(self, token):
        return self

    def fetch(self, query_id, start, end, *, progress=None, max_wait=None):
        if (start, end) not in self.reports:
            raise FlexNotAvailable("not available", 1003)
        return self.reports[(start, end)].read_bytes()


def _real_ops(store, tmp_path, reports, when):
    ledger = store.add_ledger("Real")
    ledger.save_settings(dataclasses.replace(ledger.settings(), flex_token="T", flex_query_id="Q"))
    clock = Clock(when)
    return Operations(store, ledger, client_factory=RealFlex(reports), now=clock,
                      exports_root=tmp_path / "exports"), clock


def _one_shot(path):
    statement = parse_statement(path)
    return {r.currency: r for r in reconcile(statement, convert(statement))}


@pytest.mark.skipif(not _real(_MONTHS), reason="no real month reports in examples/flex (gitignored)")
def test_catching_up_across_real_months_gives_the_converters_lines(store, tmp_path):
    months = _real(_MONTHS)
    ops, clock = _real_ops(store, tmp_path, months, dt.datetime(2026, 6, 1, 12, tzinfo=dt.timezone.utc))
    assert ops.fetch(start=D(2026, 5, 1)).added == [(D(2026, 5, 1), D(2026, 5, 31))]
    clock.when = dt.datetime(2026, 7, 1, 12, tzinfo=dt.timezone.utc)
    assert ops.fetch().added == [(D(2026, 6, 1), D(2026, 6, 30))]  # the cash joins
    ops.set_xero_dates(dict.fromkeys(ops.status().to_ask, D(2026, 4, 30)))
    for (start, end), path in zip([(D(2026, 5, 1), D(2026, 5, 31)), (D(2026, 6, 1), D(2026, 6, 30))],
                                  months.values()):
        exported = ops.export(end=end)
        expected = _one_shot(path)
        for file in exported.files:
            got = [(r[0], Decimal(r[1]), r[3], r[4]) for r in _rows(file.path)]
            want = [(str(r.date), r.amount, r.description, r.reference)
                    for r in expected[file.currency].rows]
            # The same rows; the rounding line may differ by the cents carried across months.
            assert [g for g in got if g[3] != "ROUNDING"] == [w for w in want if w[3] != "ROUNDING"]
            assert sum(g[1] for g in got) == _cents(expected[file.currency].ending_cash) - _cents(
                expected[file.currency].starting_cash)


@pytest.mark.skipif(not _real(_YEAR_AND_JUNE), reason="no real year and June reports in examples/flex")
def test_a_first_run_exports_only_the_part_xero_lacks(store, tmp_path):
    """The bug that planning step 6 found (plan 2026-12-01): a first run whose year-long period
    holds the Xero date exported the whole year's MTM. Now it exports exactly June's."""
    reports = _real(_YEAR_AND_JUNE)
    ops, _ = _real_ops(store, tmp_path, {"20250701_20260630": reports["20250701_20260630"]},
                       dt.datetime(2026, 7, 1, 12, tzinfo=dt.timezone.utc))
    ops.fetch(start=D(2025, 7, 1))
    ops.set_xero_dates(dict.fromkeys(ops.status().to_ask, D(2026, 5, 31)))
    exported = ops.export()  # monthly: June 2026
    june = _one_shot(reports["20260601_20260630"])
    for file in exported.files:
        got_mtm = [Decimal(r[1]) for r in _rows(file.path) if r[4] == "MTM"]
        want_mtm = [r.amount for r in june[file.currency].rows if r.reference == "MTM"]
        assert got_mtm == want_mtm, file.currency
        assert _total(file.path) == _cents(june[file.currency].ending_cash) - _cents(
            june[file.currency].starting_cash)


# --- Status -----------------------------------------------------------------------------


def test_status(ops):
    assert ops.status().first is None
    ops.fetch()
    status = ops.status()
    assert (status.name, status.first, status.last, status.periods, status.set_up) == (
        "My IBKR", YEAR_BEFORE, THURSDAY, 1, True)
    assert status.to_ask == ["USD"] and status.exported_through == {}
    assert (status.granularity, status.next_period) == ("monthly", (D(2026, 11, 1), D(2026, 11, 30)))
    assert (status.last_fetched, status.available_to, status.next_export) == (
        SATURDAY, THURSDAY, None)  # nothing new until a Xero date is given
    ops.set_xero_dates({"USD": D(2026, 9, 30)})
    assert ops.status().next_export == (D(2026, 10, 1), D(2026, 10, 31))


def test_documents_folder_exists():
    assert ops_module.documents_folder().name  # Windows: the known folder; elsewhere ~/Documents
