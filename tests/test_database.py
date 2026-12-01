"""database.py: data.db built from kept reports, and the queries exports and balances
read it by — lines by report date, the cash at a day, the lines either side of a day.

Synthetic Flex reports throughout; the real ones in examples/flex, when present,
are checked against the converter's own output. Needs DuckDB with httpfs linked
in (our build): PyPI's cannot write encrypted files offline, so on such an
install - CI's Linux job - every test here skips (plan D65).

Implements: AD-111, AD-112, AD-113, AD-114, AD-115, AD-116
"""

from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal

import duckdb
import pytest

from ibkr_to_xero import database, parse_statement
from ibkr_to_xero.convert import convert
from ibkr_to_xero.database import BuildFailed, Database, DatabaseError, read_report
from ibkr_to_xero.model import StatementError
from ibkr_to_xero.reconcile import reconcile

from .conftest import EXAMPLES
from .test_flex import _SECTIONS, _cash_report_row, _cash_txn, _funds, _gst, _trade


def _httpfs_linked() -> bool:
    con = duckdb.connect(config={"autoload_known_extensions": False})
    found = con.execute(
        "SELECT install_mode FROM duckdb_extensions() WHERE extension_name = 'httpfs'"
    ).fetchone()
    con.close()
    return found is not None and "STATIC" in str(found[0]).upper()


pytestmark = pytest.mark.skipif(
    not _httpfs_linked(),
    reason="this DuckDB has no httpfs linked in (PyPI's?): the store needs our build",
)

KEY = "ab" * 32
GST = Decimal("0.1")
D = dt.date


def _report(*, start="20260601", end="20260630", generated="20260701;090000",
            account="U0000000", **sections) -> bytes:
    root = ET.Element("FlexQueryResponse", queryName="test", type="AF")
    container = ET.SubElement(root, "FlexStatements", count="1")
    statement = ET.SubElement(container, "FlexStatement", accountId=account, fromDate=start,
                              toDate=end, period="", whenGenerated=generated)
    for tag in _SECTIONS:
        if tag == "AccountInformation":
            ET.SubElement(statement, tag, accountId=account, currency="USD")
            continue
        section = ET.SubElement(statement, tag)
        default = [_cash_report_row(startingCash=100, endingCash=100)] if tag == "CashReport" else []
        for row_tag, attrs in sections.get(tag, default):
            ET.SubElement(section, row_tag, attrs)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _month(month: int, *, trade_id: str, fee_id: str, starting: Decimal, fee="-1.5",
           generated=None, fee_date=None) -> bytes:
    """A month with one stock purchase (5 + 1 commission) on the 15th and one fee,
    dated `fee_date` (the 15th by default) and reported on the 15th."""
    first = dt.date(2026, month, 1)
    last = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    day = f"{first:%Y%m}15"
    ending = starting - 6 + Decimal(fee)
    return _report(
        start=f"{first:%Y%m%d}", end=f"{last:%Y%m%d}",
        generated=generated or f"{last + dt.timedelta(days=1):%Y%m%d};090000",
        CashReport=[_cash_report_row(startingCash=starting, netTradesPurchases="-5",
                                     commissions="-1", otherFees=fee, endingCash=ending)],
        Trades=[_trade(ibOrderID=trade_id, dateTime=f"{day};100000", reportDate=day)],
        CashTransactions=[_cash_txn(transactionID=fee_id, amount=fee, dateTime=fee_date or day,
                                    settleDate=fee_date or day, reportDate=day,
                                    description=f"MARKET DATA {month}")],
    )


JUNE = _month(6, trade_id="901", fee_id="101", starting=Decimal(100))
JULY = _month(7, trade_id="902", fee_id="102", starting=Decimal("92.5"))
ALL = (D(2000, 1, 1), D(2100, 1, 1))


class Kept(dict):
    """The store's originals, as ensure_current sees them: names and a reader."""

    def build(self, db, gst_rate=GST):
        return db.ensure_current(sorted(self), self.__getitem__, gst_rate)


@pytest.fixture
def db(tmp_path):
    folder = tmp_path / "O'Brien's ledger"  # an apostrophe in the path, as a user name may have
    folder.mkdir()
    with Database.open(folder / "data.db", KEY) as opened:
        yield opened


def _lines(db, start=ALL[0], end=ALL[1]):
    return db.lines_reported({c: (start, end) for c in db.currencies()})


def _keys(db, **kwargs):
    return [line.key for lines in _lines(db, **kwargs).values() for line in lines]


# --- Building ---------------------------------------------------------------------


def test_reports_become_keyed_lines_in_output_order(db):
    kept = Kept(june=JUNE, july=JULY)
    assert kept.build(db).rebuilt
    assert _keys(db) == [
        "U0000000:T:901", "U0000000:C:101", "U0000000:T:902", "U0000000:C:102",
    ]
    (first, *_), = _lines(db).values()
    assert (first.currency, first.date, first.amount, first.description, first.reference) == (
        "USD", dt.date(2026, 6, 15), Decimal("-6"), "+1 XYZ price: 5 comm: -1", "STOCK"
    )
    assert first.report_date == dt.date(2026, 6, 15)


def test_new_reports_are_added_without_a_rebuild(db):
    kept = Kept(june=JUNE)
    kept.build(db)
    kept["july"] = JULY
    result = kept.build(db)
    assert (result.rebuilt, result.added) == (False, 1)
    assert kept.build(db) == database.BuildResult(rebuilt=False, added=0)
    assert len(_keys(db)) == 4


def test_a_new_gst_rate_or_parser_version_rebuilds(db, monkeypatch):
    kept = Kept(june=JUNE)
    kept.build(db)
    assert kept.build(db, gst_rate=Decimal("0.10")).rebuilt is False  # the same rate
    assert kept.build(db, gst_rate=Decimal("0.15")).rebuilt
    monkeypatch.setattr(database, "PARSER_VERSION", 999)
    assert kept.build(db, gst_rate=Decimal("0.15")).rebuilt
    assert _keys(db) == ["U0000000:T:901", "U0000000:C:101"]


def test_forex_lines_have_their_own_keys_and_nothing_is_synthetic(db):
    forex = _report(
        CashReport=[
            _cash_report_row("AUD", startingCash=0, netTradesSales=100, endingCash=100),
            _cash_report_row("USD", startingCash=100, netTradesPurchases="-66.005",
                             commissions="-2", endingCash="31.995"),
        ],
        Trades=[_trade(assetCategory="CASH", symbol="AUD.USD", quantity="100", tradePrice="0.66",
                       proceeds="-66.005", ibCommission="-2", ibOrderID="950")],
    )
    Kept(fx=forex).build(db)
    assert _keys(db) == [
        "U0000000:T:950:fx-base", "U0000000:T:950:fx-quote", "U0000000:T:950:fx-fee",
    ]
    assert _lines(db)["USD"][0].amount == Decimal("-66.005")  # exact: an export rounds (D73)


def test_mtm_lines_are_dated_and_keyed_by_contract_and_day(db):
    mtm = _report(
        CashReport=[_cash_report_row(startingCash=100, cashSettlingMtm="-15", endingCash="85")],
        StmtFunds=[_funds(date="20260602", reportDate="20260602", amount="25"),
                   _funds(date="20260603", reportDate="20260603", amount="-40")],
    )
    Kept(mtm=mtm).build(db)
    lines = _lines(db)["USD"]
    assert [(l.key, l.date, l.report_date, l.amount, l.reference) for l in lines] == [
        ("U0000000:M:555:2026-06-02", D(2026, 6, 2), D(2026, 6, 2), Decimal("25"), "MTM"),
        ("U0000000:M:555:2026-06-03", D(2026, 6, 3), D(2026, 6, 3), Decimal("-40"), "MTM"),
    ]


def test_a_report_that_does_not_reconcile_leaves_the_database_as_it_was(db, tmp_path):
    kept = Kept(june=JUNE)
    kept.build(db)
    broken = _month(7, trade_id="902", fee_id="102", starting=Decimal("92.5"), fee="-2")
    broken = broken.replace(b'endingCash="84.5"', b'endingCash="80"')
    kept["july"] = broken
    with pytest.raises(BuildFailed, match=r"U0000000, 2026-07-01 to 2026-07-31.*reconcile"):
        kept.build(db)
    assert len(_keys(db)) == 2
    with pytest.raises(BuildFailed):
        kept.build(db, gst_rate=Decimal("0.15"))  # a rebuild fails the same way
    assert len(_keys(db)) == 2
    assert not list(tmp_path.rglob("*.new*"))


def test_of_two_reports_of_one_period_the_later_generated_wins(db):
    earlier = _month(6, trade_id="901", fee_id="101", starting=Decimal(100), fee="-1.5",
                     generated="20260701;090000")
    later = _month(6, trade_id="901", fee_id="101", starting=Decimal(100), fee="-2",
                   generated="20260705;090000")
    Kept(a_later=later, b_earlier=earlier).build(db)  # names out of time order
    fee = _lines(db)["USD"][1]
    assert fee.amount == Decimal("-2")


def test_overlapping_periods_are_refused(db):
    quarter = _report(start="20260601", end="20260731")
    with pytest.raises(BuildFailed, match="overlap"):
        Kept(june=JUNE, quarter=quarter).build(db)


def test_a_report_overlapping_a_stored_one_is_refused_too(db):
    kept = Kept(june=JUNE)
    kept.build(db)
    kept["quarter"] = _report(start="20260601", end="20260731")
    with pytest.raises(BuildFailed, match="overlap"):
        kept.build(db)
    assert len(_keys(db)) == 2


def test_a_gap_between_periods_is_refused(db):
    august = _month(8, trade_id="903", fee_id="103", starting=Decimal("92.5"))
    with pytest.raises(BuildFailed, match="gap: nothing from 2026-07-01 to 2026-07-31"):
        Kept(june=JUNE, august=august).build(db)


def test_a_report_leaving_a_gap_with_stored_ones_is_refused(db):
    kept = Kept(june=JUNE)
    kept.build(db)
    kept["august"] = _month(8, trade_id="903", fee_id="103", starting=Decimal("92.5"))
    with pytest.raises(BuildFailed, match="gap"):
        kept.build(db)
    assert len(_keys(db)) == 2


def test_periods_their_cash_lines_and_notes_are_read_back(db):
    Kept(june=JUNE, july=JULY).build(db)
    june, july = db.periods()
    assert (june.account, june.start, june.end) == ("U0000000", dt.date(2026, 6, 1),
                                                    dt.date(2026, 6, 30))
    assert db.cash(june.id, "Ending Cash") == {"USD": Decimal("92.5")}
    assert db.cash(july.id, "Starting Cash") == {"USD": Decimal("92.5")}
    assert db.currencies() == ["USD"]
    assert db.stored_range() == (D(2026, 6, 1), D(2026, 7, 31))
    assert [line.key for line in db.period_lines(july.id)] == ["U0000000:T:902", "U0000000:C:102"]
    assert db.notes(["U0000000:T:902"]) == []  # nothing to note in these months


def test_the_reconciliations_notes_are_kept(db):
    gst = _report(
        CashReport=[_cash_report_row(startingCash=100, otherFees="-1.5", salesTax="-0.15",
                                     endingCash="98.35")],
        CashTransactions=[_cash_txn()],
        SalesTaxes=[_gst()],
    )
    Kept(gst=gst).build(db)
    (note,) = db.notes(_keys(db))
    assert (note.currency, note.period_start) == ("USD", dt.date(2026, 6, 1))
    assert "folded" in note.text


def test_a_transaction_in_two_reports_is_refused(db):
    july_again = _month(7, trade_id="901", fee_id="102", starting=Decimal("92.5"))
    with pytest.raises(BuildFailed, match="repeats a transaction"):
        Kept(june=JUNE, july=july_again).build(db)


def test_a_report_without_the_statement_of_funds_cannot_be_kept():
    report = _report().replace(b"<StmtFunds />", b"")
    with pytest.raises(StatementError, match="'Statement of Funds' is missing"):
        read_report(report, GST)


def test_more_places_than_the_store_keeps_rejects():
    report = _report(
        CashReport=[_cash_report_row(startingCash=100, otherFees="-1.123456789012",
                                     endingCash="98.876543210988")],
        CashTransactions=[_cash_txn(amount="-1.123456789012")],
    )
    with pytest.raises(StatementError, match="more than 11 decimal places"):
        read_report(report, GST)


def test_values_too_large_or_too_long_reject_rather_than_crash():
    from ibkr_to_xero.database import _check_numbers
    from ibkr_to_xero.model import Statement

    def check(value):
        statement = Statement(dt.date(2026, 6, 1), dt.date(2026, 6, 30),
                              cash_report={"USD": {"Starting Cash": Decimal(value)}})
        _check_numbers(statement, [])

    check("99999999999999999999999999.12345678901")  # 26 + 11 digits: fits
    with pytest.raises(StatementError, match="too large"):
        check("1" + "0" * 27)
    with pytest.raises(StatementError, match="more than 11"):
        check("99999999999999999999999999.123456789012")


def test_trailing_zeros_past_the_scale_are_not_rounding():
    report = _report(
        CashReport=[_cash_report_row(startingCash=100, otherFees="-1.500000000000",
                                     endingCash="98.5")],
        CashTransactions=[_cash_txn(amount="-1.500000000000")],
    )
    assert read_report(report, GST).lines


# --- By report date (D73) -----------------------------------------------------------


def test_lines_are_selected_by_report_date_per_currency(db):
    # July's fee is dated in June, a backdated row reported on 15 July.
    july = _month(7, trade_id="902", fee_id="102", starting=Decimal("92.5"), fee_date="20260620")
    Kept(june=JUNE, july=july).build(db)
    june_only = db.lines_reported({"USD": (D(2026, 6, 1), D(2026, 6, 30))})
    assert [l.key for l in june_only["USD"]] == ["U0000000:T:901", "U0000000:C:101"]
    july_only = db.lines_reported({"USD": (D(2026, 7, 1), D(2026, 7, 31))})
    assert [(l.key, l.date) for l in july_only["USD"]] == [
        ("U0000000:T:902", D(2026, 7, 15)), ("U0000000:C:102", D(2026, 6, 20))]
    assert db.lines_reported({"USD": (D(2026, 7, 16), D(2026, 7, 31))}) == {}
    assert db.lines_reported({"AUD": ALL}) == {}
    assert db.lines_reported({"USD": (D(2026, 7, 2), D(2026, 7, 1))}) == {}  # empty range


def test_the_cash_at_a_day_counts_every_line_reported_by_its_end(db):
    Kept(june=JUNE, july=JULY).build(db)
    assert db.cash_on(D(2026, 5, 31)) == {"USD": Decimal(100)}  # the day before the store
    assert db.cash_on(D(2026, 6, 14)) == {"USD": Decimal(100)}
    assert db.cash_on(D(2026, 6, 15)) == {"USD": Decimal("92.5")}  # = June's Ending Cash
    assert db.cash_on(D(2026, 7, 31)) == {"USD": Decimal(85)}
    for outside in (D(2026, 5, 30), D(2026, 8, 1)):
        with pytest.raises(ValueError, match="does not reach"):
            db.cash_on(outside)


def test_the_lines_either_side_of_a_day(db):
    july = _month(7, trade_id="902", fee_id="102", starting=Decimal("92.5"), fee_date="20260620")
    Kept(june=JUNE, july=july).build(db)
    (line,) = db.either_side(D(2026, 6, 30))["USD"]  # dated by it, reported after
    assert (line.key, line.date, line.report_date) == ("U0000000:C:102", D(2026, 6, 20),
                                                         D(2026, 7, 15))
    assert db.either_side(D(2026, 6, 25))["USD"][0].key == "U0000000:C:102"
    assert db.either_side(D(2026, 7, 31)) == {}


# --- Opening ----------------------------------------------------------------------


def test_the_file_is_encrypted(tmp_path):
    with Database.open(tmp_path / "data.db", KEY) as db:
        Kept(june=JUNE).build(db)
    content = (tmp_path / "data.db").read_bytes()
    assert b"MARKET DATA" not in content and b"U0000000" not in content
    with pytest.raises(DatabaseError):
        Database.open(tmp_path / "data.db", "cd" * 32)
    with Database.open(tmp_path / "data.db", KEY) as db:
        assert len(_keys(db)) == 2


# --- The real reports ---------------------------------------------------------------


def _example_reports():
    folder = EXAMPLES / "flex"
    return sorted(folder.glob("*.xml")) if folder.is_dir() else []


def _round2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@pytest.mark.skipif(not _example_reports(), reason="no Flex reports in examples/flex (gitignored)")
def test_real_reports_build_to_the_converters_own_rows(tmp_path):
    """The store's lines are the converter's rows, exact and with MTM dated: rounded, they
    are its rows; summed, the dated MTM is its one MTM row (D70)."""
    built = 0
    for index, path in enumerate(_example_reports()):
        try:
            statement = parse_statement(path)
            results = reconcile(statement, convert(statement))
        except Exception:
            continue  # a report the converter itself rejects
        folder = tmp_path / str(index)
        folder.mkdir()
        with Database.open(folder / "data.db", KEY) as db:
            Kept(report=path.read_bytes()).build(db)
            lines = _lines(db)
        for result in results:
            expected = [(r.date, r.amount, r.description, r.reference) for r in result.rows
                        if r.reference not in ("MTM", "ROUNDING", "GST")]
            stored = lines.get(result.currency, [])
            got = [(l.date, _round2(l.amount), l.description, l.reference) for l in stored
                   if l.reference != "MTM"]
            assert got == expected, (path.name, result.currency)
            mtm = sum((r.amount for r in result.rows if r.reference == "MTM"), Decimal(0))
            dated = sum((l.amount for l in stored if l.reference == "MTM"), Decimal(0))
            assert _round2(dated) == mtm, (path.name, result.currency)
        built += 1
    assert built
