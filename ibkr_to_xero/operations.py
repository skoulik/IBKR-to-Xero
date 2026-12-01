"""What a front end does with a ledger: fetch from IBKR into the store, export from it,
the balance at a day, and the answers in between (plans 2026-11-21 and 2026-12-01).

Operations never ask. Every answer is a parameter and every question a typed
result or error, so the CLI asks on the terminal and the GUI in a dialog, over
the same calls. Each takes its ledger's lock for its whole run (D21), opens the
ledger's database, brings it up to the kept reports and closes it before it
returns.

Fetching only fills the database; exporting only reads it (D70). An export
covers a range of report dates, and the ledger remembers, per currency, only the
last report date exported (D73).

Implements: AD-120
"""

from __future__ import annotations

import calendar
import contextlib
import dataclasses
import datetime as dt
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .database import Database, Line, Report, read_report
from .flex_client import MAX_DAYS, FlexClient, FlexNotAvailable
from .model import OutputRow, ReconciliationError, StatementError, fmt_number
from .reconcile import MTM_DESCRIPTION, ROUNDING_DESCRIPTION
from .store import Ledger, LedgerSettings, Store
from .writer import write_files, write_report

STARTING, ENDING = "Starting Cash", "Ending Cash"
REPORT_NAME = "ibkr2xero_report.txt"
EXPORTS_FOLDER = "IBKR to Xero"

# Cash joins to a millionth, the reconciliation's tolerance: Flex writes a
# currency holding nothing as +-0.000000002.
_TOLERANCE = Decimal("0.000001")
_CENT = Decimal("0.01")
# The last day IBKR may have closed is found by asking (plan I3): from New
# York's yesterday, a day back on each refusal, for at most a week.
_STEP_BACK = 7
_NEW_YORK = dt.timedelta(hours=5)  # UTC less five hours: never more than an hour out
_DAY = dt.timedelta(days=1)
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# --- Errors ---------------------------------------------------------------------------


class OperationError(Exception):
    """An operation refused, and kept or wrote nothing."""


class NotSetUp(OperationError):
    """The account has no Flex token or query ID yet."""


class NothingStored(OperationError):
    """Nothing has been fetched for the account yet."""


class NotAvailable(OperationError):
    """IBKR has no statement for a range that should have one."""


class ReportRejected(OperationError):
    """A fetched report does not read, convert or reconcile, or is not of the range asked."""


class WrongAccount(OperationError):
    """The Flex query reports another IB account than the one stored."""


class DoesNotJoin(OperationError):
    """A report does not join the stored data by cash (D5, D69).

    Implements: AD-122
    """


class CurrenciesUnanswered(OperationError):
    """A currency has no date already in Xero yet (D12)."""

    def __init__(self, currencies: list[str]):
        super().__init__(
            f"The last date already in Xero is needed for {', '.join(currencies)}."
        )
        self.currencies = currencies


class OutsideStoredRange(OperationError):
    """A re-fetch, an export or a balance reaches outside the stored data."""


# --- Results --------------------------------------------------------------------------


@dataclass(frozen=True)
class Fetched:
    """What a fetch kept: periods in date order, where the stored data ends now, and the
    currencies still to be asked about (D12, D13)."""

    added: list[tuple[dt.date, dt.date]]
    through: dt.date | None
    to_ask: list[str]

    @property
    def up_to_date(self) -> bool:
        return not self.added


@dataclass(frozen=True)
class ExportedFile:
    currency: str
    path: Path
    rows: int
    summary: str


@dataclass(frozen=True)
class Exported:
    """An export's files and report; no folder when nothing was reported in its range.

    ranges: per currency, the report dates it covers. moved: the currencies whose last
    exported date moved to its end. not_moved: those it left, the range starting after
    the day following it. repeated: the currencies whose range was exported before.
    """

    folder: Path | None
    files: list[ExportedFile]
    report_path: Path | None
    report: str
    ranges: dict[str, tuple[dt.date, dt.date]] = field(default_factory=dict)
    to_check: list[str] = field(default_factory=list)  # lines either side of its ends
    moved: list[str] = field(default_factory=list)
    not_moved: list[str] = field(default_factory=list)
    repeated: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ExportPeriod:
    """A period of report dates at the account's granularity (D71, D72).

    exported: it ends on or before every currency's last exported date, so exporting
    it again repeats what went before.
    """

    start: dt.date
    end: dt.date
    exported: bool

    @property
    def label(self) -> str:
        if self.end - self.start == dt.timedelta(days=6) and self.start.weekday() == 0:
            return f"week of {self.start} to {self.end}"
        return f"{calendar.month_name[self.start.month]} {self.start.year}"


@dataclass(frozen=True)
class Balance:
    """Per currency, IBKR's cash at the end of a day, and the lines whose own date and
    report date fall either side of it (D73)."""

    day: dt.date
    cash: dict[str, Decimal]
    either_side: dict[str, list[Line]]


@dataclass(frozen=True)
class XeroCheck:
    """A balance the user gave for Xero, against IBKR's cash on that date (D73)."""

    currency: str
    day: dt.date
    xero: Decimal
    ibkr: Decimal | None  # None: the stored data does not reach that day
    either_side: list[Line]

    @property
    def matches(self) -> bool:
        return self.ibkr is not None and _round2(self.ibkr) == _round2(self.xero)


@dataclass(frozen=True)
class Change:
    """A line a re-fetch adds, removes or changes; `exported` says whether it was exported."""

    kind: str  # "added", "removed", "changed"
    currency: str
    old: Line | None
    new: Line | None
    exported: str | None  # "exported", or None


@dataclass(frozen=True)
class PeriodChanges:
    start: dt.date
    end: dt.date
    changes: list[Change]
    cash: list[str]  # Starting or Ending Cash that moved


@dataclass(frozen=True)
class Refetched:
    """A re-fetch, not kept until `keep` is called with it (D5, D66)."""

    periods: list[PeriodChanges]
    breaks: list[str]  # where it would not join the stored data (D69)
    reports: list[tuple[bytes, Report]] = field(repr=False)

    @property
    def changed(self) -> bool:
        return any(p.changes or p.cash for p in self.periods)


@dataclass(frozen=True)
class Status:
    name: str
    accounts: dict[str, str]  # IB account -> base currency
    set_up: bool  # a Flex token and query ID entered
    first: dt.date | None
    last: dt.date | None
    periods: int
    last_generated: dt.datetime | None
    exported_through: dict[str, dt.date | None]
    to_ask: list[str]
    granularity: str
    next_period: tuple[dt.date, dt.date] | None  # the next not yet available, if any
    last_fetched: dt.datetime | None = None  # when a fetch last ran to the end, aware
    available_to: dt.date | None = None  # the last day IBKR may have closed (I3)
    next_export: tuple[dt.date, dt.date] | None = None  # what a click on Export would write


# --- The operations -------------------------------------------------------------------


class Operations:
    """The operations on one ledger of an open store.

    `client_factory(token)` makes the Flex client, `now()` returns the time as an aware
    datetime, `progress(text)` hears IBKR's progress while a report is generated, and
    `exports_root` is where export folders go: the testing seams.

    Implements: AD-120
    """

    def __init__(
        self,
        store: Store,
        ledger: Ledger,
        *,
        client_factory: Callable[[str], FlexClient] = FlexClient,
        now: Callable[[], dt.datetime] | None = None,
        progress: Callable[[str], None] | None = None,
        exports_root: Path | None = None,
    ):
        self.store = store
        self.ledger = ledger
        self._client_factory = client_factory
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._progress = progress
        self._exports_root = exports_root

    @property
    def name(self) -> str:
        """The account's display name (D20)."""
        for entry in self.store.ledgers():
            if entry.id == self.ledger.id:
                return entry.name
        return self.ledger.id

    @property
    def exports_root(self) -> Path:
        """Implements: AD-130"""
        return self._exports_root or documents_folder() / EXPORTS_FOLDER

    # --- Fetching -----------------------------------------------------------------

    def fetch(self, start: dt.date | None = None) -> Fetched:
        """Catch up from the end of the stored data to the last day IBKR has closed (D1, D2).

        With nothing stored, the first run: the last 365 days, or from `start` for an
        account younger than that (D13).

        Implements: AD-121, AD-123
        """
        added: list[tuple[dt.date, dt.date]] = []
        with self._open() as (db, settings):
            client = self._client(settings)
            last_closed = self.last_closed()
            periods = db.periods()
            if not periods:
                first = start or last_closed - (MAX_DAYS - 1) * _DAY
                if first > last_closed:
                    raise NotAvailable(f"IBKR has closed no day from {first} yet.")
                got = self._request(client, settings, first, last_closed, step_back=True)
                if got is None:
                    raise NotAvailable(f"IBKR has closed no day from {first} yet.")
                data, report = got
                settings = self._record_account(settings, report)
                self._keep(db, settings, [data])
                added.append(_span(report))
            else:
                if start is not None:
                    raise OperationError(
                        f"A start date is for the first fetch only; the stored data runs "
                        f"from {periods[0].start} to {periods[-1].end}."
                    )
                previous = periods[-1]
                while previous.end < last_closed:
                    begin = previous.end + _DAY
                    end = min(last_closed, begin + (MAX_DAYS - 1) * _DAY)
                    got = self._request(client, settings, begin, end, step_back=end == last_closed)
                    if got is None:
                        break  # nothing closed since the stored end
                    data, report = got
                    self._check_account(report, settings)
                    _check_joins(db.cash(previous.id, ENDING), report.cash(STARTING),
                                 f"{previous.end} and {begin}")
                    self._keep(db, settings, [data])
                    added.append(_span(report))
                    previous = db.periods()[-1]
                    if previous.end < end:
                        break  # stepped back: the days after it are not closed yet
            result = Fetched(added, db.periods()[-1].end, self._to_ask(db, settings))
            self._mark_fetched()
        self._sync_index(settings)
        return result

    def set_xero_dates(
        self,
        dates: Mapping[str, dt.date | None],
        balances: Mapping[str, Decimal] | None = None,
    ) -> None:
        """Per currency, the last date already in Xero (None: nothing is), and Xero's
        balance on it where the user gives one (D12, D73). The dates are where exporting
        starts from: the last exported dates.

        Implements: AD-123
        """
        balances = dict(balances or {})
        for currency in [*dates, *balances]:
            if not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError(f"not a currency code: {currency!r}")
        for currency in balances:
            if dates.get(currency) is None:
                raise ValueError(f"a balance for {currency} needs its date in Xero")
        with self.ledger.locked():
            settings = self.ledger.settings()
            self.ledger.save_settings(dataclasses.replace(
                settings,
                exported_through={**settings.exported_through, **dates},
                xero_balances={
                    **{c: b for c, b in settings.xero_balances.items() if c not in dates},
                    **balances,
                },
            ))

    def fetch_back(self) -> Fetched:
        """Fetch backwards, 365 days at a time, to the day after the earliest Xero date (D12).

        Implements: AD-123
        """
        added: list[tuple[dt.date, dt.date]] = []
        with self._open() as (db, settings):
            periods = db.periods()
            if not periods:
                raise NothingStored("Nothing has been fetched for this account yet.")
            dates = [d for d in settings.exported_through.values() if d is not None]
            if dates:
                target = min(dates) + _DAY
                client = None
                first = periods[0]
                while target < first.start:
                    client = client or self._client(settings)
                    end = first.start - _DAY
                    begin = max(target, end - (MAX_DAYS - 1) * _DAY)
                    data, report = self._request(client, settings, begin, end, step_back=False)
                    self._check_account(report, settings)
                    _check_joins(report.cash(ENDING), db.cash(first.id, STARTING),
                                 f"{end} and {first.start}")
                    self._keep(db, settings, [data])
                    added.insert(0, _span(report))
                    first = db.periods()[0]
            periods = db.periods()
            result = Fetched(added, periods[-1].end, self._to_ask(db, settings))
            if added:
                self._mark_fetched()
        return result

    def check_xero_balances(self) -> list[XeroCheck]:
        """Xero's balances the user gave, against IBKR's cash on their dates (D73): shown,
        never refused.

        Implements: AD-123
        """
        with self._open() as (db, settings):
            first, last = db.stored_range()
            checks = []
            for currency, xero in sorted(settings.xero_balances.items()):
                day = settings.exported_through.get(currency)
                if day is None:
                    continue
                if first is None or not first - _DAY <= day <= last:
                    checks.append(XeroCheck(currency, day, xero, None, []))
                    continue
                ibkr = db.cash_on(day).get(currency, Decimal(0))
                checks.append(XeroCheck(currency, day, xero, ibkr,
                                        db.either_side(day).get(currency, [])))
            return checks

    # --- Exporting ----------------------------------------------------------------

    def export_periods(self) -> list[ExportPeriod]:
        """The periods available at the account's granularity, newest first (D71, D72).

        Implements: AD-125
        """
        with self._open() as (db, settings):
            return self._periods(db, settings)

    def export(
        self,
        start: dt.date | None = None,
        end: dt.date | None = None,
        folder: Path | None = None,
        skip_zero: bool = False,
    ) -> Exported:
        """The lines reported from `start` to `end`, per currency, written; the last
        exported dates moved on (D73, D74).

        `start` defaults, per currency, to the day after its last exported date, `end` to
        the end of the newest period available. A range ending on or before a currency's
        last exported date repeats an export: the front ends ask before (AD-126).

        Implements: AD-124, AD-126, AD-130
        """
        with self._open() as (db, settings):
            first, last = db.stored_range()
            if first is None:
                raise NothingStored("Nothing has been fetched for this account yet.")
            to_ask = self._to_ask(db, settings)
            if to_ask:
                raise CurrenciesUnanswered(to_ask)
            if start is not None and end is not None and end < start:
                raise ValueError(f"the range ends before it starts: {start} to {end}")
            if start is not None and start < first:
                raise OutsideStoredRange(
                    f"The stored data starts on {first}: an export cannot start before it."
                )
            if end is not None and end > last:
                raise OutsideStoredRange(
                    f"The stored data ends on {last}: fetch first, or export up to then."
                )
            if end is None:
                end = self._default_end(db, settings)
                if end is None:
                    nxt = self._next_period(db, settings)
                    which = f", {nxt[0]} to {nxt[1]}," if nxt else ""
                    return Exported(None, [], None, f"Nothing to export yet: the next period"
                                    f"{which} is not ready at IBKR.\n")
            marks = self._marks(settings, first)
            ranges = {
                currency: ((start or mark + _DAY), end)
                for currency, mark in marks.items()
            }
            ranges = {c: r for c, r in ranges.items() if r[0] <= r[1]}
            short = sorted(c for c, r in ranges.items() if r[0] < first)
            if short:
                raise OutsideStoredRange(
                    f"The stored data starts on {first}, after the last date exported for "
                    f"{', '.join(short)}: fetch back to it first."
                )
            lines = db.lines_reported(ranges)
            if not lines:
                return Exported(None, [], None, "Nothing to export: nothing was reported "
                                f"from {_first_day(ranges, start, end)} to {end}.\n", ranges)
            ranges = {c: ranges[c] for c in lines}
            moved = [c for c in lines if ranges[c][0] <= marks[c] + _DAY and end > marks[c]]
            not_moved = [c for c in lines if ranges[c][0] > marks[c] + _DAY]
            repeated = [c for c in lines if ranges[c][0] <= marks[c]]
            to_check = _either_side(db, ranges)
            when = self._local_now()
            begin = min(r[0] for r in ranges.values())
            target = folder or _new_folder(
                self.exports_root / _safe(self.name), f"{when:%Y-%m-%d} {begin} to {end}"
            )
            heading = [
                f"IBKR to Xero export: {self.name} ({', '.join(settings.accounts) or '?'})",
                f"made {when:%Y-%m-%d %H:%M}: every transaction reported from {begin} to {end}",
            ]
            footer = []
            if repeated:
                footer.append(f"This repeats an export for {', '.join(repeated)}: importing it "
                              "again would put its lines into Xero twice.")
            if not_moved:
                footer.append(f"The last exported date stays where it was for "
                              f"{', '.join(not_moved)}: this range starts after the day "
                              "following it.")
            exported = self._write(db, target, lines, ranges, skip_zero, heading, footer, to_check)
            if moved:
                try:
                    with self.ledger.locked():
                        current = self.ledger.settings()
                        self.ledger.save_settings(dataclasses.replace(
                            current,
                            exported_through={**current.exported_through,
                                              **{c: end for c in moved}},
                        ))
                except BaseException:
                    _remove_written(exported)
                    raise
            return dataclasses.replace(exported, ranges=ranges, moved=moved,
                                       not_moved=not_moved, repeated=repeated)

    # --- The balance at a day ------------------------------------------------------

    def balance(self, day: dt.date | None = None) -> Balance:
        """Per currency, IBKR's cash at the end of `day`, by default the end of the stored
        data, and the lines either side of it (D73).

        Implements: AD-144
        """
        with self._open() as (db, _):
            first, last = db.stored_range()
            if first is None:
                raise NothingStored("Nothing has been fetched for this account yet.")
            day = day or last
            if not first - _DAY <= day <= last:
                raise OutsideStoredRange(
                    f"The stored data runs from {first} to {last}: a balance is known from "
                    f"the end of {first - _DAY} to the end of {last}."
                )
            return Balance(day, db.cash_on(day), db.either_side(day))

    # --- Re-fetching --------------------------------------------------------------

    def refetch(self, start: dt.date, end: dt.date) -> Refetched:
        """Fetch the stored periods from `start` to `end` again, each with its own dates, and
        say what changed; nothing is kept (D5, D66).

        Implements: AD-127
        """
        if end < start:
            raise ValueError(f"the range ends before it starts: {start} to {end}")
        with self._open() as (db, settings):
            periods = db.periods()
            if not periods:
                raise NothingStored("Nothing has been fetched for this account yet.")
            if start < periods[0].start or end > periods[-1].end:
                raise OutsideStoredRange(
                    f"The stored data runs from {periods[0].start} to {periods[-1].end}; "
                    "a re-fetch stays inside it."
                )
            touched = [p for p in periods if p.start <= end and start <= p.end]
            client = self._client(settings)
            reports: list[tuple[bytes, Report]] = []
            changes: list[PeriodChanges] = []
            marks = self._marks(settings, periods[0].start)
            for period in touched:
                data, report = self._request(client, settings, period.start, period.end,
                                             step_back=False)
                self._check_account(report, settings)
                reports.append((data, report))
                changes.append(_compare(db, period.id, report, marks))
            breaks = _breaks(db, periods, [r for _, r in reports])
            return Refetched(changes, breaks, reports)

    def keep(self, refetched: Refetched) -> None:
        """Keep a re-fetch: its reports replace the stored ones of their periods (AD-115).

        Implements: AD-127
        """
        with self._open() as (db, settings):
            spans = {(p.start, p.end) for p in db.periods()}
            if any(_span(report) not in spans for _, report in refetched.reports):
                raise OperationError("The stored data changed since the re-fetch: re-fetch again.")
            breaks = _breaks(db, db.periods(), [r for _, r in refetched.reports])
            if breaks:
                raise DoesNotJoin("The re-fetch does not join the stored data: " + "; ".join(breaks))
            self._keep(db, settings, [data for data, _ in refetched.reports])

    # --- Status -------------------------------------------------------------------

    def status(self) -> Status:
        """Implements: AD-128"""
        with self._open() as (db, settings):
            periods = db.periods()
            return Status(
                name=self.name,
                accounts=dict(settings.accounts),
                set_up=bool(settings.flex_token and settings.flex_query_id),
                first=periods[0].start if periods else None,
                last=periods[-1].end if periods else None,
                periods=len(periods),
                last_generated=max((p.generated_at for p in periods), default=None),
                exported_through=dict(settings.exported_through),
                to_ask=self._to_ask(db, settings),
                granularity=settings.granularity,
                next_period=self._next_period(db, settings) if periods else None,
                last_fetched=settings.last_fetched,
                available_to=self.last_closed(),
                next_export=self._next_export(db, settings) if periods else None,
            )

    def _next_export(self, db: Database, settings: LedgerSettings) -> tuple[dt.date, dt.date] | None:
        """What a click on Export would write: from the day after the earliest last exported
        date to the newest period's end; None while nothing new is due."""
        first, _ = db.stored_range()
        end = self._default_end(db, settings)
        marks = self._marks(settings, first)
        if end is None or not marks or self._to_ask(db, settings):
            return None
        start = min(marks.values()) + _DAY
        return (start, end) if start <= end else None

    def last_closed(self) -> dt.date:
        """The latest day IBKR may have closed: yesterday in New York (I3).

        Implements: AD-121
        """
        return (self._now().astimezone(dt.timezone.utc) - _NEW_YORK).date() - _DAY

    # --- Within an operation ------------------------------------------------------

    @contextlib.contextmanager
    def _open(self) -> Iterator[tuple[Database, LedgerSettings]]:
        """The ledger locked, its database open and current (D21, D6).

        Implements: AD-132, AD-133
        """
        with self.ledger.locked():
            settings = self.ledger.settings()
            with Database.open(self.ledger.data_db, self.ledger.database_key) as db:
                db.ensure_current(self.ledger.originals(), self.ledger.read_original,
                                  settings.gst_rate)
                yield db, settings

    def _client(self, settings: LedgerSettings) -> FlexClient:
        """Implements: AD-134"""
        if not (settings.flex_token and settings.flex_query_id):
            raise NotSetUp("The account has no Flex token and query ID yet.")
        return self._client_factory(settings.flex_token)

    def _request(
        self, client: FlexClient, settings: LedgerSettings, start: dt.date, end: dt.date,
        *, step_back: bool,
    ) -> tuple[bytes, Report] | None:
        """One report from `start`, ending on `end` or, stepping back, on the last day IBKR
        has closed; None when it has closed none since `start` (I3).

        Implements: AD-121, AD-122
        """
        lowest = max(start, end - (_STEP_BACK - 1) * _DAY) if step_back else end
        ask = end
        while True:
            try:
                data = client.fetch(settings.flex_query_id, start, ask, progress=self._progress)
            except FlexNotAvailable:
                if ask > lowest:
                    ask -= _DAY
                    continue
                if step_back and start >= lowest:
                    return None
                raise NotAvailable(
                    f"IBKR has no statement from {start} to {ask}. Before the account was "
                    "funded there is none: if it is younger, start later."
                ) from None
            return data, self._check_report(data, settings, start, ask)

    def _check_report(
        self, data: bytes, settings: LedgerSettings, start: dt.date, end: dt.date
    ) -> Report:
        """Implements: AD-122"""
        try:
            report = read_report(data, settings.gst_rate)
        except (StatementError, ReconciliationError) as error:
            raise ReportRejected(
                f"IBKR's report from {start} to {end} cannot be kept: {error}"
            ) from None
        if _span(report) != (start, end):
            raise ReportRejected(
                f"IBKR's report covers {report.statement.period_start} to "
                f"{report.statement.period_end}, not {start} to {end} as asked."
            )
        return report

    def _check_account(self, report: Report, settings: LedgerSettings) -> None:
        """Implements: AD-122"""
        account = report.statement.account
        if settings.accounts and account not in settings.accounts:
            raise WrongAccount(
                f"The Flex query reports IB account {account}, but this account holds "
                f"{', '.join(settings.accounts)}: check its query ID."
            )

    def _record_account(self, settings: LedgerSettings, report: Report) -> LedgerSettings:
        """The first report says which IB account the ledger is, and its base currency (D20)."""
        self._check_account(report, settings)
        statement = report.statement
        if statement.account in settings.accounts:
            return settings
        accounts = {**settings.accounts, statement.account: statement.base_currency}
        settings = dataclasses.replace(settings, accounts=accounts)
        self.ledger.save_settings(settings)
        return settings

    def _keep(self, db: Database, settings: LedgerSettings, reports: list[bytes]) -> None:
        """Keep reports and build them in; one the build refuses is taken out again."""
        before = set(self.ledger.originals())
        names = [self.ledger.add_original(data) for data in reports]
        try:
            db.ensure_current(self.ledger.originals(), self.ledger.read_original, settings.gst_rate)
        except BaseException:
            for name in names:
                if name not in before:
                    self.ledger.remove_original(name)
            raise

    def _mark_fetched(self) -> None:
        """When a fetch ran to the end, whether it found anything new or not; under the
        ledger's lock, which the operation holds."""
        settings = self.ledger.settings()
        self.ledger.save_settings(dataclasses.replace(settings, last_fetched=self._now()))

    def _to_ask(self, db: Database, settings: LedgerSettings) -> list[str]:
        return [c for c in db.currencies() if c not in settings.exported_through]

    def _marks(self, settings: LedgerSettings, first: dt.date) -> dict[str, dt.date]:
        """Per currency, the last report date exported; "nothing in Xero yet" counts as the
        day before the stored data starts."""
        return {
            currency: mark if mark is not None else first - _DAY
            for currency, mark in settings.exported_through.items()
        }

    def _periods(self, db: Database, settings: LedgerSettings) -> list[ExportPeriod]:
        """Implements: AD-125"""
        if settings.granularity == "flexible":
            return []
        first, last = db.stored_range()
        if first is None:
            return []
        marks = self._marks(settings, first)
        out = []
        start = _period_start(first, settings.granularity)
        if start < first:
            start = _period_end(start, settings.granularity) + _DAY
        while (end := _period_end(start, settings.granularity)) <= last:
            exported = bool(marks) and all(mark >= end for mark in marks.values())
            out.append(ExportPeriod(start, end, exported))
            start = end + _DAY
        return out[::-1]

    def _default_end(self, db: Database, settings: LedgerSettings) -> dt.date | None:
        """The end of the newest period available, or under flexible the stored data's end;
        None when no period ends after every last exported date."""
        first, last = db.stored_range()
        if settings.granularity == "flexible":
            return last
        periods = self._periods(db, settings)
        marks = self._marks(settings, first)
        if not periods or (marks and all(m >= periods[0].end for m in marks.values())):
            return None
        return periods[0].end

    def _next_period(self, db: Database, settings: LedgerSettings) -> tuple[dt.date, dt.date] | None:
        """The period after the newest available: when it becomes available."""
        if settings.granularity == "flexible":
            return None
        _, last = db.stored_range()
        start = _period_start(last + _DAY, settings.granularity)  # holds `last` too, unless it ends a period
        return start, _period_end(start, settings.granularity)

    def _sync_index(self, settings: LedgerSettings) -> None:
        """The index lists the IB accounts the first fetch found (D20); after the ledger's
        lock is released, since the store's is always taken first (D21)."""
        for entry in self.store.ledgers():
            if entry.id == self.ledger.id and entry.accounts != tuple(settings.accounts):
                self.store.set_accounts(self.ledger.id, settings.accounts)

    def _local_now(self) -> dt.datetime:
        return self._now().astimezone().replace(microsecond=0)

    def _write(
        self, db: Database, target: Path, lines: dict[str, list[Line]],
        ranges: Mapping[str, tuple[dt.date, dt.date]], skip_zero: bool,
        heading: list[str], footer: list[str], to_check: list[str],
    ) -> Exported:
        """The CSVs, named for the account (D68): MTM summed (D74), rounded against IBKR's
        cash (D73); and the report.

        Implements: AD-130, AD-138, AD-143
        """
        name = _safe(self.name)
        files: dict[str, list[OutputRow]] = {}
        currencies: dict[str, str] = {}
        summaries: dict[str, str] = {}
        for currency, currency_lines in lines.items():
            start, end = ranges[currency]
            rows = _export_rows(db, currency, currency_lines, start, end)
            kept = [row for row in rows if not (skip_zero and row.amount == 0)]
            if not kept:
                continue
            filename = f"{name} {currency}.csv"
            files[filename] = kept
            currencies[filename] = currency
            total = sum((row.amount for row in kept), Decimal(0))
            summaries[filename] = (
                f"{len(kept)} transactions reported {start} to {end}, dated "
                f"{min(r.date for r in kept)} to {max(r.date for r in kept)}, "
                f"total {fmt_number(total)}"
                + (f" ({len(rows) - len(kept)} zero-amount skipped)"
                   if len(kept) < len(rows) else "")
            )
        report = list(heading)
        for filename in files:
            report.append(f"  {filename}: {summaries[filename]}")
        notes = db.notes(line.key for currency_lines in lines.values() for line in currency_lines)
        if notes:
            report.append("notes from the periods these come from:")
            report += [f"  {n.currency}, {n.period_start} to {n.period_end}: {n.text}" for n in notes]
        if to_check:
            report.append("dated and reported either side of the range's ends — what Xero's "
                          "balance, by date, may differ by:")
            report += [f"  {item}" for item in to_check]
        report += footer
        text = "\n".join(report) + "\n"
        paths = write_files(files, target, report_name=REPORT_NAME)
        report_path = write_report(target, REPORT_NAME, text)
        exported = [
            ExportedFile(currencies[path.name], path, len(files[path.name]), summaries[path.name])
            for path in paths
        ]
        return Exported(target, exported, report_path, text, dict(ranges), to_check)


# --- Helpers --------------------------------------------------------------------------


def documents_folder() -> Path:
    """The user's Documents folder; on Windows wherever it has been moved (D68).

    Implements: AD-130
    """
    if sys.platform == "win32":
        try:
            return _known_folder("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")
        except OSError:
            pass
    return Path.home() / "Documents"


def _known_folder(guid_text: str) -> Path:
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    guid = uuid.UUID(guid_text)
    value = GUID(guid.time_low, guid.time_mid, guid.time_hi_version,
                 (ctypes.c_ubyte * 8)(*guid.bytes[8:]))
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    path = ctypes.c_wchar_p()
    if shell32.SHGetKnownFolderPath(ctypes.byref(value), 0, None, ctypes.byref(path)) != 0:
        raise OSError("no Documents folder")
    try:
        return Path(path.value)
    finally:
        ole32.CoTaskMemFree(path)


def _safe(name: str) -> str:
    """A name a file name can hold: each character it cannot becomes "-" (D68)."""
    return _UNSAFE.sub("-", name).strip(" .") or "account"


def _new_folder(parent: Path, name: str) -> Path:
    """A folder not there yet: ` 2`, ` 3` added for another the same day (D68)."""
    candidate, number = parent / name, 2
    while candidate.exists():
        candidate, number = parent / f"{name} {number}", number + 1
    return candidate


def _remove_written(exported: Exported) -> None:
    for path in [file.path for file in exported.files] + [exported.report_path]:
        if path is not None:
            path.unlink(missing_ok=True)
    if exported.folder is not None:
        with contextlib.suppress(OSError):
            exported.folder.rmdir()  # only if it is empty: one the export made


def _round2(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _export_rows(
    db: Database, currency: str, lines: list[Line], start: dt.date, end: dt.date
) -> list[OutputRow]:
    """One currency's rows: each line rounded, MTM summed into one dated `end` (D74), and
    ROUNDING, so that the rows add up to IBKR's cash at `end` less its cash before `start`,
    each rounded to the cent (D73).

    Implements: AD-124, AD-143
    """
    rows = [_row(line) for line in lines if line.reference != "MTM"]
    mtm = sum((line.amount for line in lines if line.reference == "MTM"), Decimal(0))
    if any(line.reference == "MTM" for line in lines):
        rows.append(OutputRow(date=end, amount=mtm, description=MTM_DESCRIPTION, reference="MTM"))
    rows = [dataclasses.replace(row, amount=_round2(row.amount)) for row in rows]
    before = db.cash_on(start - _DAY).get(currency, Decimal(0))
    after = db.cash_on(end).get(currency, Decimal(0))
    residual = _round2(after) - _round2(before) - sum((r.amount for r in rows), Decimal(0))
    if abs(residual) > Decimal("0.005") * (len(rows) + 2):
        raise OperationError(
            f"{currency}: the rounded rows reported {start} to {end} are {residual} away from "
            "IBKR's cash; nothing was written"
        )
    if residual:
        rows.append(OutputRow(date=end, amount=residual, description=ROUNDING_DESCRIPTION,
                              reference="ROUNDING"))
    return rows


def _row(line: Line) -> OutputRow:
    return OutputRow(date=line.date, amount=line.amount, description=line.description,
                     reference=line.reference)


def _either_side(db: Database, ranges: Mapping[str, tuple[dt.date, dt.date]]) -> list[str]:
    """Lines dated and reported either side of each range's ends (D73)."""
    found = []
    for currency, (start, end) in sorted(ranges.items()):
        for boundary in (start - _DAY, end):
            for line in db.either_side(boundary).get(currency, []):
                side = ("reported after" if line.date <= boundary else "dated after")
                found.append(f"{currency} {line.date} {fmt_number(line.amount)} "
                             f"{line.description}: reported {line.report_date}, {side} "
                             f"{boundary}")
    return found


def _first_day(ranges: Mapping[str, tuple[dt.date, dt.date]], start: dt.date | None,
               end: dt.date) -> dt.date:
    return start or min((r[0] for r in ranges.values()), default=end)


def _period_start(day: dt.date, granularity: str) -> dt.date:
    if granularity == "weekly":
        return day - dt.timedelta(days=day.weekday())
    return day.replace(day=1)


def _period_end(start: dt.date, granularity: str) -> dt.date:
    if granularity == "weekly":
        return start + dt.timedelta(days=6)
    return start.replace(day=calendar.monthrange(start.year, start.month)[1])


def _span(report: Report) -> tuple[dt.date, dt.date]:
    return report.statement.period_start, report.statement.period_end


def _check_joins(before: Mapping[str, Decimal], after: Mapping[str, Decimal], where: str) -> None:
    """Implements: AD-122"""
    problems = _join_problems(before, after)
    if problems:
        raise DoesNotJoin(
            f"The cash does not join between {where}: {'; '.join(problems)}. Something "
            "already stored has changed at IBKR: re-fetch the stored days before it."
        )


def _join_problems(before: Mapping[str, Decimal], after: Mapping[str, Decimal]) -> list[str]:
    problems = []
    for currency in sorted(set(before) | set(after)):
        ended, starts = before.get(currency, Decimal(0)), after.get(currency, Decimal(0))
        if abs(ended - starts) > _TOLERANCE:
            problems.append(f"{currency} ends at {fmt_number(ended)}, then starts at "
                            f"{fmt_number(starts)}")
    return problems


def _breaks(db: Database, periods: list, reports: list[Report]) -> list[str]:
    """Where re-fetched reports would not join their stored neighbours, or each other (D69).

    Implements: AD-127
    """
    if not reports:
        return []
    breaks: list[str] = []
    first, last = _span(reports[0])[0], _span(reports[-1])[1]
    before = [p for p in periods if p.end == first - _DAY]
    after = [p for p in periods if p.start == last + _DAY]
    if before:
        problems = _join_problems(db.cash(before[0].id, ENDING), reports[0].cash(STARTING))
        if problems:
            breaks.append(f"at {first}: {'; '.join(problems)} — widen the re-fetch to start "
                          f"before {first}")
    for earlier, later in zip(reports, reports[1:]):
        problems = _join_problems(earlier.cash(ENDING), later.cash(STARTING))
        if problems:
            breaks.append(f"IBKR's own reports do not join at {_span(later)[0]}: "
                          f"{'; '.join(problems)}")
    if after:
        problems = _join_problems(reports[-1].cash(ENDING), db.cash(after[0].id, STARTING))
        if problems:
            breaks.append(f"at {last}: {'; '.join(problems)} — widen the re-fetch to end "
                          f"after {last}")
    return breaks


def _compare(db: Database, period_id: int, report: Report,
             marks: Mapping[str, dt.date]) -> PeriodChanges:
    """Implements: AD-127"""
    old = {line.key: line for line in db.period_lines(period_id)}
    new = {line.key: line for line, _, _ in report.lines}

    def exported(line: Line) -> str | None:
        mark = marks.get(line.currency)
        return "exported" if mark is not None and line.report_date <= mark else None

    def same(a: Line, b: Line) -> bool:
        return (a.date, a.amount, a.description, a.reference) == (b.date, b.amount, b.description,
                                                                     b.reference)

    changes = [Change("added", line.currency, None, line, None)
               for key, line in new.items() if key not in old]
    for key, line in old.items():
        if key not in new:
            changes.append(Change("removed", line.currency, line, None, exported(line)))
        elif not same(line, new[key]):
            changes.append(Change("changed", line.currency, line, new[key], exported(line)))
    cash = []
    for which in (STARTING, ENDING):
        problems = _join_problems(db.cash(period_id, which), report.cash(which))
        cash += [f"{which}: {p.replace('ends at', 'was').replace('then starts at', 'now')}"
                 for p in problems]
    start, end = _span(report)
    return PeriodChanges(start, end, changes, cash)
