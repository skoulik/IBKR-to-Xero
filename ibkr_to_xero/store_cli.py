"""The CLI's commands over the store: ibkr2xero fetch | export | balance | refetch |
status | account | password | start-over (plans 2026-11-21 and 2026-12-01, D15).

`cli.main` hands over when the first word names one of them; anything else is a
statement file, converted as before. The questions an operation needs answered are
asked here, on the terminal: operations never ask.

Implements: AD-135, AD-129
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import sys
from collections.abc import Callable
from pathlib import Path

from decimal import Decimal, InvalidOperation

from . import texts, vault
from .database import DatabaseError
from .flex_client import FlexClient, FlexError
from .model import ReconciliationError, StatementError, fmt_number
from .operations import Exported, Fetched, OperationError, Operations, Refetched
from .store import (
    GRANULARITIES,
    CannotRemember,
    Ledger,
    NoStore,
    NoSuchLedger,
    PasswordNeeded,
    Store,
    StoreError,
    WrongPassword,
    default_folder,
)

# The scrypt cost of a new password; tests make it cheap.
STORE_COST = vault.DEFAULT_COST

_REMEMBER_WARNING = texts.REMEMBER_WARNING


class NeedsTerminal(Exception):
    """A question has to be asked, and there is no terminal to ask it on."""


def _stdin_is_terminal() -> bool:
    """Whether questions can be asked on standard input.

    `isatty()` is not enough on Windows: it is true of `NUL`, and a command run with its
    input from it - by a scheduled task, a script - waited forever at a password prompt
    nobody could see, getpass reading the console directly. There only a console counts,
    and `GetConsoleMode` succeeds on nothing else.

    Implements: AD-137
    """
    stdin = sys.stdin
    if stdin is None or not stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = msvcrt.get_osfhandle(stdin.fileno())
    except (OSError, ValueError):
        return False
    get_mode = ctypes.WinDLL("kernel32").GetConsoleMode
    get_mode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    get_mode.restype = wintypes.BOOL
    return bool(get_mode(handle, ctypes.byref(wintypes.DWORD())))


class Terminal:
    """Where questions are asked and answers read; tests replace it.

    Implements: AD-137
    """

    @property
    def interactive(self) -> bool:
        return _stdin_is_terminal()

    def ask(self, prompt: str) -> str:
        return input(prompt)

    def secret(self, prompt: str) -> str:
        return getpass.getpass(prompt)

    def out(self, text: str = "") -> None:
        print(text)

    def err(self, text: str) -> None:
        print(text, file=sys.stderr)


class _Run:
    """One command's surroundings: the terminal and the seams handed to Operations."""

    def __init__(self, args, terminal: Terminal, client_factory, now, exports_root):
        self.args = args
        self.term = terminal
        self.client_factory = client_factory
        self.now = now
        self.exports_root = exports_root

    @property
    def folder(self) -> Path:
        return self.args.store or default_folder()

    def need_terminal(self, what: str) -> None:
        if not self.term.interactive:
            raise NeedsTerminal(f"{what}, and there is no terminal to ask on.")

    def open_store(self) -> Store:
        """The store, with the remembered key or else the password asked for (D9)."""
        try:
            return Store.open(self.folder)
        except NoStore:
            raise NoStore(
                f"There is no store in {self.folder} yet: `ibkr2xero account add NAME` makes one."
            ) from None
        except PasswordNeeded:
            self.need_terminal("The store's password is needed")
        for _ in range(3):
            password = self.term.secret("Password for the store: ")
            try:
                return Store.open(self.folder, password)
            except WrongPassword:
                self.term.err("The password is wrong.")
        raise WrongPassword("The password is wrong.")

    def ledger(self, store: Store) -> Ledger:
        if self.args.account:
            return store.find_ledger(self.args.account)
        entries = store.ledgers()
        if len(entries) == 1:
            return store.ledger(entries[0].id)
        if not entries:
            raise NoSuchLedger("The store has no accounts yet: `ibkr2xero account add NAME`.")
        names = ", ".join(entry.name for entry in entries)
        raise NoSuchLedger(f"The store has several accounts: name one with -a ({names}).")

    def operations(self, store: Store | None = None) -> Operations:
        """Implements: AD-131"""
        store = store or self.open_store()
        return Operations(
            store, self.ledger(store),
            client_factory=self.client_factory,
            now=self.now,
            progress=lambda text: self.term.err(f"  IBKR: {text}"),
            exports_root=self.exports_root,
        )

    def yes(self, prompt: str) -> bool:
        while True:
            answer = self.term.ask(f"{prompt} [y/n] ").strip().lower()
            if answer in ("y", "yes"):
                return True
            if answer in ("n", "no"):
                return False

    def new_password(self) -> str:
        for _ in range(3):
            first = self.term.secret("New password: ")
            if not first:
                self.term.err("A password cannot be empty.")
                continue
            if self.term.secret("The same again: ") == first:
                return first
            self.term.err("The two differ.")
        raise OperationError("No password was set.")


def main(
    argv: list[str],
    *,
    terminal: Terminal | None = None,
    client_factory: Callable[[str], FlexClient] = FlexClient,
    now: Callable[[], dt.datetime] | None = None,
    exports_root: Path | None = None,
) -> int:
    """Implements: AD-135, AD-136"""
    args = _parser().parse_args(argv)
    run = _Run(args, terminal or Terminal(), client_factory, now, exports_root)
    try:
        return args.handler(run)
    except KeyboardInterrupt:
        run.term.err("Interrupted.")
        return 130
    except (NeedsTerminal, OperationError, StoreError, DatabaseError, FlexError, StatementError,
            ReconciliationError, FileExistsError, ValueError) as error:
        run.term.err(f"error: {error}")
        if args.nothing:
            run.term.err(args.nothing)
        return 2


# --- The commands ---------------------------------------------------------------------


def _fetch(run: _Run) -> int:
    """Implements: AD-121, AD-123"""
    ops = run.operations()
    result = ops.fetch(start=run.args.start)
    _print_fetched(run, result)
    if not result.added:
        run.term.out(f"Up to date: IBKR has closed no day after {result.through} yet.")
    _answer_currencies(run, ops, result.to_ask)
    return 0


def _export(run: _Run) -> int:
    """Implements: AD-124, AD-126"""
    ops = run.operations()
    args = run.args
    _answer_currencies(run, ops, ops.status().to_ask)
    if args.start is not None:
        marks = ops.status().exported_through
        again = sorted(c for c, mark in marks.items() if mark is not None and args.start <= mark)
        if again:
            run.need_terminal("Exporting again a range already exported has to be confirmed")
            run.term.out(texts.REPEAT_WARNING.format(currencies=", ".join(again),
                                                     start=args.start))
            if not run.yes("Export it again?"):
                run.term.out("Nothing exported.")
                return 0
    exported = ops.export(args.start, args.to, args.output_dir, args.skip_zero)
    _show_export(run, exported)
    return 0


def _balance(run: _Run) -> int:
    """Implements: AD-144"""
    balance = run.operations().balance(run.args.date)
    run.term.out(f"IBKR's cash at the end of {balance.day}:")
    for currency, amount in sorted(balance.cash.items()):
        run.term.out(f"  {currency} {fmt_number(amount.quantize(Decimal('0.01')))}")
    lines = [(c, line) for c, ls in sorted(balance.either_side.items()) for line in ls]
    if lines:
        run.term.out("Xero, by transaction date, differs by these, dated and reported either "
                     "side of that day:")
        for currency, line in lines:
            run.term.out(f"  {currency} {line.date} {fmt_number(line.amount)} {line.description} "
                         f"(reported {line.report_date})")
    return 0


def _refetch(run: _Run) -> int:
    """Implements: AD-127"""
    ops = run.operations()
    refetched = ops.refetch(run.args.start, run.args.to)
    _show_refetch(run, refetched)
    if not refetched.changed:
        run.term.out("Nothing has changed at IBKR; nothing kept.")
        return 0
    if refetched.breaks:
        run.term.err("The re-fetch does not join the stored data, so it cannot be kept:")
        for item in refetched.breaks:
            run.term.err(f"  {item}")
        return 2
    run.need_terminal("Whether to keep the re-fetch has to be asked")
    if not run.yes("Keep the re-fetched reports in place of the stored ones?"):
        run.term.out("Not kept.")
        return 0
    ops.keep(refetched)
    run.term.out("Kept.")
    exported = [c for p in refetched.periods for c in p.changes if c.exported]
    if exported:
        run.term.out("Already exported, so correct these in Xero by hand if they were imported:")
        for change in exported:
            run.term.out(f"  {_change_text(change)}")
    return 0


def _status(run: _Run) -> int:
    """Implements: AD-128"""
    status = run.operations().status()
    accounts = ", ".join(f"{a} (base {b})" for a, b in status.accounts.items()) or "none yet"
    run.term.out(f"{status.name}: IB account {accounts}")
    if not status.set_up:
        run.term.out("  no Flex token and query ID yet: `ibkr2xero account token` and `query`")
    if status.first:
        fetched = (f", last fetched {status.last_fetched.astimezone():%Y-%m-%d %H:%M}"
                   if status.last_fetched else "")
        run.term.out(f"  stored {status.first} to {status.last}, {status.periods} period(s)"
                     f"{fetched}; IBKR has closed up to {status.available_to}, probably")
    else:
        run.term.out("  nothing fetched yet: `ibkr2xero fetch`")
    for currency, date in sorted(status.exported_through.items()):
        run.term.out(f"  {currency}: exported up to {date}" if date else
                     f"  {currency}: nothing exported yet; nothing in Xero before the stored data")
    for currency in status.to_ask:
        run.term.out(f"  {currency}: the last date in Xero not given yet")
    run.term.out(f"  exports {status.granularity}"
                 + (f"; the next period, {status.next_period[0]} to {status.next_period[1]}, "
                    "is not ready at IBKR" if status.next_period else ""))
    return 0


def _account(run: _Run) -> int:
    """Implements: AD-136, AD-137"""
    args = run.args
    if args.action == "add":
        if not args.name:
            raise ValueError("`account add` needs the account's name")
        try:
            store = run.open_store()
        except NoStore:
            store = _create_store(run)
        run.need_terminal("The Flex token has to be asked")
        query = args.value or run.term.ask("Flex query ID: ").strip()
        token = run.term.secret("Flex token (not shown): ").strip()
        ledger = store.add_ledger(args.name)
        _save(ledger, flex_query_id=query, flex_token=token)
        run.term.out(f"Account {args.name!r} added. Fetch its reports with `ibkr2xero fetch`"
                     + (f" -a {args.name!r}." if len(store.ledgers()) > 1 else "."))
        return 0
    store = run.open_store()
    if args.action == "list":
        entries = store.ledgers()
        if not entries:
            run.term.out("No accounts yet.")
        for entry in entries:
            run.term.out(f"{entry.name}: {', '.join(entry.accounts) or 'not fetched yet'}")
        return 0
    if not args.name:
        raise ValueError(f"`account {args.action}` needs the account's name")
    ledger = store.find_ledger(args.name)
    if args.action == "rename":
        if not args.value:
            raise ValueError("`account rename` needs the new name")
        store.rename_ledger(ledger.id, args.value)
        run.term.out(f"Renamed to {args.value!r}.")
    elif args.action == "remove":
        run.need_terminal("Removing an account has to be confirmed")
        run.term.out(texts.REMOVE_WARNING)
        typed = run.term.ask("Type the account's name to confirm: ").strip()
        if typed.casefold() != args.name.strip().casefold():
            run.term.out("Not removed.")
            return 0
        store.remove_ledger(ledger.id)
        run.term.out("Removed.")
    elif args.action == "token":
        run.need_terminal("The Flex token has to be asked")
        token = run.term.secret("New Flex token (not shown): ").strip()
        _save(ledger, flex_token=token)
        run.term.out("Token saved.")
    elif args.action == "query":
        if not args.value:
            raise ValueError("`account query` needs the query ID")
        _save(ledger, flex_query_id=args.value.strip())
        run.term.out("Query ID saved.")
    elif args.action == "gst":
        try:
            rate = Decimal((args.value or "").strip().rstrip("%")) / 100
        except InvalidOperation:
            rate = None
        if rate is None or not 0 <= rate < 1:
            raise ValueError("`account gst` needs the rate in percent, e.g. 10")
        _save(ledger, gst_rate=rate)
        run.term.out(f"GST rate {fmt_number(rate * 100)}% saved.")
    elif args.action == "granularity":
        if args.value not in GRANULARITIES:
            raise ValueError(f"`account granularity` needs one of {', '.join(GRANULARITIES)}")
        _save(ledger, granularity=args.value)
        run.term.out(f"Exports {args.value} from now on.")
    return 0


def _password(run: _Run) -> int:
    """Implements: AD-136"""
    store = run.open_store()
    if run.args.remember:
        store.set_remembered(True)
        run.term.out("This computer remembers the store's key now. " + _REMEMBER_WARNING)
    elif run.args.forget:
        store.set_remembered(False)
        run.term.out("This computer no longer remembers the store's key.")
    else:
        run.need_terminal("The new password has to be asked")
        store.change_password(run.new_password(), cost=STORE_COST)
        run.term.out("Password changed.")
    return 0


def _start_over(run: _Run) -> int:
    """Implements: AD-136"""
    run.need_terminal("Starting over has to be confirmed")
    run.term.out(f"This sets the store in {run.folder} aside, renamed with "
                 f"'(password forgotten {dt.date.today()})', and makes a new, empty one. "
                 "Nothing is deleted: the old password still opens the old store.")
    if not run.yes("Start over?"):
        run.term.out("Nothing changed.")
        return 0
    store = Store.start_over(run.folder, run.new_password(), cost=STORE_COST)
    _offer_remember(run, store)
    run.term.out("A new store is ready: `ibkr2xero account add NAME`.")
    return 0


# --- Questions --------------------------------------------------------------------------


def _create_store(run: _Run) -> Store:
    """The first `account add` makes the store (D9).

    Implements: AD-137
    """
    run.need_terminal("A new store needs a password")
    run.term.out(f"Making a store for the fetched reports in {run.folder}.")
    store = Store.create(run.folder, run.new_password(), cost=STORE_COST)
    _offer_remember(run, store)
    return store


def _offer_remember(run: _Run, store: Store) -> None:
    run.term.out(_REMEMBER_WARNING)
    if run.yes("Remember the password on this computer, so it is not asked again?"):
        try:
            store.set_remembered(True)
        except CannotRemember as error:
            run.term.err(f"Not remembered: {error}")


def _answer_currencies(run: _Run, ops: Operations, to_ask: list[str]) -> None:
    """Per new currency, the last date already in Xero; then fetch back to it (D12, D13).

    Implements: AD-137, AD-123
    """
    while to_ask:
        if not run.term.interactive:
            run.term.out(f"Not asked, with no terminal: the last date already in Xero for "
                         f"{', '.join(to_ask)}. Run `ibkr2xero fetch` from a terminal to answer.")
            return
        run.term.out(f"For {', '.join(to_ask)}: the last date already in Xero (YYYY-MM-DD), or "
                     "'none' if Xero has nothing of it yet.")
        same = _ask_date(run, "One date for all? Type it, or press Enter to answer one by one: ",
                         empty_ok=True)
        dates = {}
        for currency in to_ask:
            dates[currency] = same if same else _ask_xero_date(run, currency)
        run.term.out(texts.XERO_BALANCE_HINT + " Press Enter to skip one.")
        balances = {}
        for currency in to_ask:
            if dates[currency] is not None:
                amount = _ask_amount(run, f"{currency}: Xero's balance at the end of "
                                     f"{dates[currency]}: ")
                if amount is not None:
                    balances[currency] = amount
        ops.set_xero_dates(dates, balances)
        back = ops.fetch_back()
        _print_fetched(run, back)
        to_ask = back.to_ask
        _show_xero_checks(run, ops, set(balances))


def _ask_xero_date(run: _Run, currency: str) -> dt.date | None:
    while True:
        text = run.term.ask(f"{currency}: last date already in Xero: ").strip()
        if text.lower() == "none":
            start = _ask_date(run, f"{currency}: export it from which date? (Enter: everything "
                              "fetched) ", empty_ok=True)
            return start - dt.timedelta(days=1) if start else None
        try:
            return dt.date.fromisoformat(text)
        except ValueError:
            run.term.err("A date is YYYY-MM-DD, or 'none'.")


def _ask_date(run: _Run, prompt: str, *, empty_ok: bool) -> dt.date | None:
    while True:
        text = run.term.ask(prompt).strip()
        if not text and empty_ok:
            return None
        try:
            return dt.date.fromisoformat(text)
        except ValueError:
            run.term.err("A date is YYYY-MM-DD.")


def _ask_amount(run: _Run, prompt: str) -> Decimal | None:
    while True:
        text = run.term.ask(prompt).strip().replace(",", "")
        if not text:
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            run.term.err("An amount is a number, such as -1234.56; Enter skips.")


def _show_xero_checks(run: _Run, ops: Operations, currencies: set[str]) -> None:
    """Implements: AD-123, AD-137"""
    for check in ops.check_xero_balances():
        if check.currency not in currencies:
            continue
        if check.ibkr is None:
            run.term.out(f"  {check.currency}: the stored data does not reach {check.day}; "
                         "not checked")
        elif check.matches:
            run.term.out(f"  {check.currency}: Xero's {fmt_number(check.xero)} on {check.day} "
                         "matches IBKR")
        else:
            ibkr = check.ibkr.quantize(Decimal("0.01"))
            run.term.out(f"  {check.currency}: Xero's {fmt_number(check.xero)} on {check.day} "
                         f"differs from IBKR's {fmt_number(ibkr)} by "
                         f"{fmt_number(check.xero - ibkr)}")
            for line in check.either_side:
                run.term.out(f"    {line.date} {fmt_number(line.amount)} {line.description} "
                             f"(reported {line.report_date})")


def _save(ledger: Ledger, **changes) -> None:
    import dataclasses

    with ledger.locked():
        ledger.save_settings(dataclasses.replace(ledger.settings(), **changes))


# --- Output ---------------------------------------------------------------------------


def _print_fetched(run: _Run, result: Fetched) -> None:
    for start, end in result.added:
        run.term.out(f"  fetched {start} to {end}")


def _show_export(run: _Run, exported: Exported) -> None:
    if not exported.files:
        run.term.out(exported.report.strip())
        return
    for file in exported.files:
        run.term.out(f"  {file.path}: {file.summary}")
    for item in exported.to_check:
        run.term.out(f"  either side of the range: {item}")
    if exported.repeated:
        run.term.out(f"  repeats an export for {', '.join(exported.repeated)}")
    if exported.not_moved:
        run.term.out(f"  the last exported date stays for {', '.join(exported.not_moved)}")
    if exported.report_path:
        run.term.out(f"  report saved to {exported.report_path}")


def _show_refetch(run: _Run, refetched: Refetched) -> None:
    for period in refetched.periods:
        if not (period.changes or period.cash):
            run.term.out(f"  {period.start} to {period.end}: unchanged")
            continue
        run.term.out(f"  {period.start} to {period.end}:")
        for change in period.changes:
            run.term.out(f"    {_change_text(change)}")
        for item in period.cash:
            run.term.out(f"    {item}")


def _change_text(change) -> str:
    def text(line):
        return f"{line.date} {fmt_number(line.amount)} {line.description}"

    if change.kind == "added":
        body = f"added   {change.currency} {text(change.new)}"
    elif change.kind == "removed":
        body = f"removed {change.currency} {text(change.old)}"
    else:
        body = f"changed {change.currency} {text(change.old)} -> {text(change.new)}"
    if change.exported:
        body += " (exported)"
    return body


# --- Arguments ------------------------------------------------------------------------


def _date(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from None


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", type=Path, default=None, metavar="DIR",
                        help="the store's folder (default: the one for this user)")
    picks = argparse.ArgumentParser(add_help=False)
    picks.add_argument("-a", "--account", default=None, metavar="NAME",
                       help="the account to work on; may be left out when there is only one")

    parser = argparse.ArgumentParser(
        prog="ibkr2xero",
        description="Work on the store of reports fetched from IBKR's Flex Web Service. "
        "`ibkr2xero FILE` converts one statement file, as before.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name, handler, help_text, nothing, parents=(common, picks)):
        p = sub.add_parser(name, parents=list(parents), help=help_text, description=help_text)
        p.set_defaults(handler=handler, nothing=nothing)
        return p

    p = command("fetch", _fetch, "fetch what IBKR has closed since the stored data ends",
                "Nothing more was kept.")
    p.add_argument("--from", dest="start", type=_date, metavar="DATE",
                   help="first fetch only: start here, for an account younger than a year")

    p = command("export", _export, "export what IBKR reported since the last export",
                "No output files were written.")
    p.add_argument("--from", dest="start", type=_date, metavar="DATE",
                   help="the first report date (default: the day after the last one exported)")
    p.add_argument("--to", type=_date, metavar="DATE",
                   help="the last report date (default: the end of the newest period at the "
                   "account's granularity)")
    p.add_argument("-o", "--output-dir", type=Path, default=None, metavar="DIR",
                   help="write the files here (default: a new folder under Documents)")
    p.add_argument("-s", "--skip-zero-transactions", dest="skip_zero", action="store_true",
                   help="leave zero-amount transactions out of the files")

    p = command("balance", _balance, "IBKR's cash at the end of a day, to reconcile Xero with",
                "")
    p.add_argument("--date", type=_date, metavar="DATE",
                   help="the day (default: the end of the stored data)")

    p = command("refetch", _refetch, "fetch stored days again and show what changed at IBKR",
                "Nothing was kept.")
    p.add_argument("--from", dest="start", type=_date, metavar="DATE", required=True)
    p.add_argument("--to", type=_date, metavar="DATE", required=True)

    command("status", _status, "what is stored for an account, and what awaits an answer", "")

    p = command("account", _account, "add, list, rename or remove accounts; replace a token "
                "or query ID; set the GST rate or the export granularity", "",
                parents=(common,))
    p.add_argument("action", choices=("add", "list", "rename", "remove", "token", "query",
                                       "gst", "granularity"))
    p.add_argument("name", nargs="?", help="the account's name")
    p.add_argument("value", nargs="?",
                   help="rename: the new name; query and add: the Flex query ID; gst: the rate "
                   f"in percent; granularity: {', '.join(GRANULARITIES)}")
    p.set_defaults(account=None)

    p = command("password", _password, "change the store's password, or what this computer "
                "remembers", "", parents=(common,))
    group = p.add_mutually_exclusive_group()
    group.add_argument("--remember", action="store_true",
                       help="remember the store's key on this computer")
    group.add_argument("--forget", action="store_true",
                       help="forget the store's key on this computer")

    command("start-over", _start_over, "set the store aside and make a new one, for a "
            "forgotten password", "", parents=(common,))
    return parser
