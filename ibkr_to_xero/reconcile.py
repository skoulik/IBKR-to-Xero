"""Cross-check converted transactions against the statement's Cash Report.

The Cash Report is the source of truth: per currency it lists Starting Cash,
Ending Cash and the cash-flow components in between. Reconciliation enforces:

1. Cash Report internal consistency: Starting + sum(components) == Ending.
2. Every component maps to a section we converted, and the section's converted
   cash matches the component sum exactly (to EPS).
3. Unknown components with nonzero amounts => reject.
4. "Cash Settling MTM" becomes a tagged synthetic row. Where the statement
   itemises it (a Flex report's Statement of Funds), its dated MTM rows are
   checked against the component first, and replaced by that one row.
5. The GST component must decompose as GST at the ledger's rate (10% by
   default): the part embedded in trade Comm/Fee must be ~0 or ~the rate of the
   Commissions component, and the unattributed remainder (GST on account fees;
   no dated row in this export) must equal the rate of a subset of the Fees
   rows — verified, listed in the notes,
   and emitted as one tagged synthetic row. Unverifiable GST => reject, unless
   accept_unattributed_gst is set. When the embedded side verifies, trade rows
   displaying a commission gain an "(incl. GST)" qualifier; when the fee-side
   subset is unambiguous, each contributing fee row gains an
   "(excl. GST {amount})" qualifier naming its share.
6. After rounding to 2 dp, any residual within tolerance becomes a tagged
   ROUNDING row; beyond tolerance => reject.

All failures across all currencies are gathered into one ReconciliationError
so the user sees the complete picture; no output is written on failure.

For the store (for_store=True, plan D70) every check holds, but no synthetic
row is made: the dated MTM rows stay as they are, the rows stay unrounded
(an export rounds), and GST that no row carries rejects.

Implements: AD-017, AD-011, AD-047, AD-049, AD-050, AD-051, AD-052, AD-142
"""

from __future__ import annotations

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

from .gst import DEFAULT_RATE, fee_gst, percent
from .model import (
    MTM_SECTION,
    CurrencyResult,
    OutputRow,
    ReconciliationError,
    Statement,
    StatementError,
    TaxKind,
)

# Exact-arithmetic checks tolerate only representation noise, not real cash.
EPS = Decimal("0.000001")
CENT = Decimal("0.01")

MTM_COMPONENT = "Cash Settling MTM"
MTM_DESCRIPTION = "Cash Settling MTM (futures)"
ROUNDING_DESCRIPTION = "Rounding adjustment (2dp vs IB full precision)"
GST_DESCRIPTION = "GST (not itemised in statement)"

# Cap on distinct partial sums the GST subset search may hold. Real fee rows
# repeat amounts heavily (monthly charge/cancel pairs), so the sum space stays
# near range/granularity; hitting this cap means the input is pathological.
_MAX_GST_SUMS = 1 << 17

# Cash Report component -> statement section whose converted rows must sum to it.
_COMPONENT_SECTION = {
    "Trades (Sales)": "Trades",
    "Trades (Purchase)": "Trades",
    "Commissions": "Trades",  # commissions are embedded in each trade's Comm/Fee
    "GST": "Trades",  # GST on commissions is part of Comm/Fee (see envelope check)
    "Transaction Fees": "Trades",  # stamp duty etc. is embedded in trade Comm/Fee too
    "Dividends": "Dividends",
    "Payment In Lieu of Dividends": "Dividends",
    "Withholding Tax": "Withholding Tax",
    "Broker Interest Paid and Received": "Interest",
    "Bond Interest Paid and Received": "Interest",  # coupons + accrued interest rows
    "Other Fees": "Fees",
    "Deposits": "Deposits & Withdrawals",
    "Withdrawals": "Deposits & Withdrawals",
    "Account Transfers": "Deposits & Withdrawals",
}

# Converted rows are grouped into check buckets by source section; corporate
# action cash flows through the Trades (Sales)/(Purchase) components, and
# post-trade commission adjustments through the Commissions component.
_SECTION_BUCKET = {
    "Corporate Actions": "Trades",
    "Commission Adjustments": "Trades",
}

# Non-cash informational lines of the Cash Report (Stock Yield Enhancement
# Program collateral tracking). They sit outside the Starting->Ending cash
# flow and are excluded from all sums regardless of value.
_INFORMATIONAL_COMPONENTS = {
    "Ending Settled Cash",
    "Starting Collateral Value",
    "Net Securities Lent Activity",
    "Ending Collateral Value",
    "Net Cash Balance",
    "Net Settled Cash Balance",
}


def _round2(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _displays_commission(row: OutputRow) -> bool:
    return " comm: " in row.description or " commission: " in row.description


def _with_gst_qualifier(row: OutputRow) -> OutputRow:
    """Mark a verified GST-inclusive commission in the description.

    '... comm: -6.11'                         -> '... comm: -6.11 (incl. GST)'
    '... comm: -22.15 (incl. stamp duty ...)' -> '... (incl. GST, incl. stamp duty ...)'
    """
    description = row.description
    if "(incl. " in description:
        description = description.replace("(incl. ", "(incl. GST, incl. ", 1)
    else:
        description += " (incl. GST)"
    return replace(row, description=description)


def _with_fee_gst_qualifier(row: OutputRow, rate: Decimal) -> OutputRow:
    """Mark a fee row whose GST share was verified and attributed.

    'Withdrawal Fee' -> 'Withdrawal Fee (excl. GST 1.50)'

    The GST cash itself is not in this row (it sits in the synthetic GST
    row), hence "excl."; the amount is displayed unsigned like the rate it is.
    """
    gst = _round2(abs(row.amount) * rate)
    return replace(row, description=f"{row.description} (excl. GST {gst})")


def _attribute_gst_gap(
    gap: Decimal, fee_rows: list[OutputRow], rate: Decimal
) -> tuple[str, list[OutputRow]]:
    """Explain gap as GST at `rate` on a subset of this currency's Fees rows.

    Implements: AD-051 (with the GST checks in reconcile)

    Returns (status, contributing_rows) with status one of:
      "full"      — the rate of all fee rows == gap (rows = all of them)
      "unique"    — exactly one subset matches (rows = that subset)
      "ambiguous" — several subsets match (charge/cancel pairs etc.); the gap
                    is consistent with GST on fees but no specific rows
                    can honestly be named (rows = [])
      "none"      — nothing matches, or the sum space blew past _MAX_GST_SUMS
    """
    values = [row.amount * rate for row in fee_rows]
    if values and abs(sum(values) - gap) <= EPS:
        return "full", list(fee_rows)
    # Subset-sum over exact Decimals: achievable sum -> (subset count capped
    # at 2, indices of one witness subset). The empty subset never matches:
    # gap is only ever nonzero beyond EPS.
    sums: dict[Decimal, tuple[int, tuple[int, ...]]] = {Decimal(0): (1, ())}
    for i, value in enumerate(values):
        merged = dict(sums)
        for partial, (count, witness) in sums.items():
            total = partial + value
            if total in merged:
                merged_count, merged_witness = merged[total]
                merged[total] = (min(2, merged_count + count), merged_witness)
            else:
                merged[total] = (count, witness + (i,))
        if len(merged) > _MAX_GST_SUMS:
            return "none", []
        sums = merged
    matches = [
        (count, witness)
        for total, (count, witness) in sums.items()
        if abs(total - gap) <= EPS
    ]
    if not matches:
        return "none", []
    if len(matches) == 1 and matches[0][0] == 1:
        return "unique", [fee_rows[i] for i in matches[0][1]]
    return "ambiguous", []


def reconcile(
    statement: Statement,
    converted: dict[str, list[OutputRow]],
    *,
    gst_rate: Decimal = DEFAULT_RATE,
    accept_unattributed_gst: bool = False,
    for_store: bool = False,
) -> list[CurrencyResult]:
    """Validate all currencies; return ready-to-write results or raise.

    Raises ReconciliationError describing every failed check in every
    currency. Currencies without cash activity yield no result (no file).
    gst_rate is the ledger's (plan D57), Australia's 10% by default.
    accept_unattributed_gst accepts a GST amount that cannot be verified as
    GST on specific rows (it must still pass the envelope check).
    for_store: the rows a store keeps — dated, unrounded, none synthetic (D70).
    """
    pct = percent(gst_rate)
    report = statement.cash_report
    if not report:
        raise StatementError("statement has no Cash Report; cannot reconcile")
    itemised = statement.mtm is not None
    if for_store and not itemised:
        raise StatementError(
            "a report kept in the store needs its Statement of Funds, which dates Cash "
            "Settling MTM; add the section to the Flex query"
        )
    if for_store and accept_unattributed_gst:
        raise ValueError("the store never accepts unattributed GST")
    errors: list[str] = []
    results: list[CurrencyResult] = []

    txfees_by_currency: dict[str, Decimal] = {}
    for item in statement.tax_items:
        if item.kind is TaxKind.STAMP_DUTY:
            txfees_by_currency[item.currency] = (
                txfees_by_currency.get(item.currency, Decimal(0)) + item.amount
            )

    fee_currency = {txn.id: txn.currency for txn in statement.cash_txns}
    folded_gst: dict[str, Decimal] = {}
    for fee_id, amount in fee_gst(statement).items():
        currency = fee_currency[fee_id]
        folded_gst[currency] = folded_gst.get(currency, Decimal(0)) + amount

    stray = sorted(set(converted) - set(report))
    if stray:
        errors.append(
            f"transactions found for currencies missing from Cash Report: {', '.join(stray)}"
        )

    for currency in sorted(report):
        components = dict(report[currency])
        rows = list(converted.get(currency, []))
        notes: list[str] = []

        try:
            starting = components.pop("Starting Cash")
            ending = components.pop("Ending Cash")
        except KeyError as exc:
            errors.append(f"{currency}: Cash Report is missing {exc.args[0]!r}")
            continue
        for informational in _INFORMATIONAL_COMPONENTS:
            components.pop(informational, None)
        mtm = components.pop(MTM_COMPONENT, None)

        # (3) Unknown components: any real cash we don't understand => reject.
        for component, amount in sorted(components.items()):
            if component not in _COMPONENT_SECTION and amount != 0:
                errors.append(
                    f"{currency}: unmapped Cash Report component {component!r} "
                    f"with nonzero amount {amount}"
                )

        # (1) Cash Report internal consistency.
        component_sum = sum(components.values(), Decimal(0)) + (mtm or Decimal(0))
        if abs(starting + component_sum - ending) > EPS:
            errors.append(
                f"{currency}: Cash Report does not add up: starting {starting} "
                f"+ components {component_sum} != ending {ending} "
                f"(off by {starting + component_sum - ending})"
            )

        # (2) Component sums vs converted section sums. The GST component
        # needs an envelope check: the part levied on commissions is embedded
        # in trade Comm/Fee (so it is already inside the trade rows), but the
        # part levied on account fees appears in no dated row anywhere in the
        # statement. That unattributed gap must stay within the GST component
        # (same sign, not larger), and is emitted as a tagged synthetic row.
        expected_by_section: dict[str, Decimal] = {}
        for component, amount in components.items():
            section = _COMPONENT_SECTION.get(component)
            if section:
                expected_by_section[section] = (
                    expected_by_section.get(section, Decimal(0)) + amount
                )
        if itemised:
            # The dated MTM rows must add up to the component like any section.
            expected_by_section[MTM_SECTION] = mtm or Decimal(0)
        actual_by_section: dict[str, Decimal] = {}
        for row in rows:
            bucket = _SECTION_BUCKET.get(row.source_section, row.source_section)
            actual_by_section[bucket] = actual_by_section.get(bucket, Decimal(0)) + row.amount
        gst = components.get("GST", Decimal(0))
        # GST the source links to a fee is already folded into that fee's row
        # (plan D19): that part of the GST component is checked with the fees,
        # and only the rest is left for the trades and the checks below.
        folded = folded_gst.get(currency, Decimal(0))
        if folded:
            expected_by_section["Fees"] = expected_by_section.get("Fees", Decimal(0)) + folded
            expected_by_section["Trades"] = expected_by_section.get("Trades", Decimal(0)) - folded
            gst -= folded
            notes.append(f"GST {_round2(folded)} on fees folded into their rows")
        gst_gap = Decimal(0)
        for section in sorted(set(expected_by_section) | set(actual_by_section)):
            expected = expected_by_section.get(section, Decimal(0))
            actual = actual_by_section.get(section, Decimal(0))
            gap = expected - actual
            if abs(gap) <= EPS:
                continue
            if (
                section == "Trades"
                and gst != 0
                and (gap < 0) == (gst < 0)
                and abs(gap) <= abs(gst) + EPS
            ):
                gst_gap = gap
                continue
            errors.append(
                f"{currency}: section {section!r} transactions sum to {actual} "
                f"but Cash Report says {expected} (off by {actual - expected})"
            )

        # (2b) Transaction Fees (stamp duty etc.) are embedded in trade
        # Comm/Fee; the section is a breakdown, not extra cash. Its rows must
        # still sum to the component, or something is off.
        txfees_section = txfees_by_currency.get(currency, Decimal(0))
        txfees_component = components.get("Transaction Fees", Decimal(0))
        if abs(txfees_section - txfees_component) > EPS:
            errors.append(
                f"{currency}: Transaction Fees section rows sum to {txfees_section} "
                f"but Cash Report says {txfees_component}"
            )

        # (2c) Embedded-side GST cross-check: the part of the GST component
        # already inside trade Comm/Fee must be ~0 (exchanges whose brokerage
        # attracts no GST) or ~the rate of the Commissions component.
        if gst != 0:
            embedded = gst - gst_gap
            commissions = components.get("Commissions", Decimal(0))
            if abs(embedded) <= EPS:
                pass
            elif abs(embedded - commissions * gst_rate) <= EPS:
                notes.append(
                    f"GST embedded in trades {_round2(embedded)} = {pct} of "
                    f"Commissions component {commissions}"
                )
                # The check just verified that every commission in this
                # currency carries GST inside it: say so on each trade
                # row that displays one.
                rows = [
                    _with_gst_qualifier(row)
                    if row.source_section == "Trades" and _displays_commission(row)
                    else row
                    for row in rows
                ]
            elif accept_unattributed_gst:
                notes.append(
                    f"GST embedded in trades {_round2(embedded)} is neither zero nor "
                    f"{pct} of Commissions component {commissions}; accepted unverified "
                    f"(--accept-unattributed-gst)"
                )
            else:
                errors.append(
                    f"{currency}: GST embedded in trades {embedded} is neither zero "
                    f"nor {pct} of the Commissions component {commissions} ({pct} would "
                    f"be {commissions * gst_rate}); re-run with "
                    f"--accept-unattributed-gst to accept it unverified"
                )

        # (4) Synthetic MTM row for futures cash settlement: for a one-shot
        # conversion one row, in place of the dated rows where there are any
        # (D74); the store keeps the dated rows.
        if for_store:
            count = sum(1 for r in rows if r.source_section == MTM_SECTION)
            if count:
                notes.append(f"{MTM_COMPONENT} {mtm} in {count} dated row(s)")
        elif mtm is not None and mtm != 0:
            rows = [r for r in rows if r.source_section != MTM_SECTION]
            rows.append(
                OutputRow(
                    date=statement.period_end,
                    amount=mtm,
                    description=MTM_DESCRIPTION,
                    reference="MTM",
                    source_section="Cash Report",
                )
            )
            notes.append(f"synthetic MTM row for {MTM_COMPONENT}: {mtm}")

        # (4b) Synthetic row for GST charged on account fees: real cash with
        # no per-item rows anywhere in this export (IB itemises it only in the
        # separate Statement of Funds report). The amount must be *verified*
        # as GST on this currency's Fees rows before it is accepted.
        if gst_gap != 0 and for_store:
            # Flex itemises GST (D19): a remainder no row carries is unexplained.
            errors.append(
                f"{currency}: GST {_round2(gst_gap)} of the GST component {gst} is carried "
                "by no row of the report; the store keeps only GST the report itemises "
                "(GST Details)"
            )
        elif gst_gap != 0:
            candidates = [
                r for r in rows if r.source_section == "Fees" and r.amount != 0
            ]
            status, subset = _attribute_gst_gap(gst_gap, candidates, gst_rate)
            if status == "none" and not accept_unattributed_gst:
                shown = ", ".join(
                    f"{r.date} {r.description!r} {_round2(r.amount)} "
                    f"({pct}: {_round2(r.amount * gst_rate)})"
                    for r in candidates
                )
                errors.append(
                    f"{currency}: unattributed GST {_round2(gst_gap)} cannot be "
                    f"verified: no combination of {pct} GST on Fees rows adds up to it "
                    f"(candidates: {shown or 'none'}); re-run with "
                    f"--accept-unattributed-gst to accept it as a lump sum"
                )
            rows.append(
                OutputRow(
                    date=statement.period_end,
                    amount=gst_gap,
                    description=GST_DESCRIPTION,
                    reference="GST",
                    source_section="",
                )
            )
            # Display quantized to cents: IB truncates Cash Report components
            # at ~9 decimals, so raw embedded/unattributed figures can carry
            # nanocent dust that is just their display rounding, not cash.
            notes.append(
                f"synthetic GST row (GST component {gst}, embedded in trades "
                f"{_round2(gst - gst_gap)}, unattributed {_round2(gst_gap)})"
            )
            if status in ("full", "unique"):
                # The subset is unambiguous: say so on each contributing fee
                # row. The subset holds the same objects as `rows`, so match
                # by identity (amounts and descriptions can repeat).
                attributed = {id(r) for r in subset}
                rows = [
                    _with_fee_gst_qualifier(r, gst_rate) if id(r) in attributed else r
                    for r in rows
                ]
                which = (
                    "all" if status == "full" else f"{len(subset)} of {len(candidates)}"
                )
                notes.append(
                    f"unattributed GST {_round2(gst_gap)} automatically attributed "
                    f"as {pct} of {which} Fees row(s):"
                )
                for r in subset:
                    notes.append(
                        f"  {r.date} {r.description}: {_round2(r.amount)} "
                        f"-> GST {_round2(r.amount * gst_rate)}"
                    )
            elif status == "ambiguous":
                notes.append(
                    f"unattributed GST is consistent with {pct} GST on the Fees "
                    "section, but multiple fee-row combinations match; not itemised"
                )
            elif accept_unattributed_gst:
                notes.append(
                    "unattributed GST accepted unverified (--accept-unattributed-gst)"
                )

        if not rows:
            continue  # no cash activity in this currency: no file

        if for_store:
            # Kept exact and dated: an export rounds against IBKR's cash (D73).
            results.append(CurrencyResult(currency, rows, starting, ending, notes))
            continue

        # (5) Rounding residual, in the 2dp world the accounting system lives in.
        # Implements: AD-048
        rows = [replace(r, amount=_round2(r.amount)) for r in rows]
        rounded_sum = sum((r.amount for r in rows), Decimal(0))
        residual = _round2(ending) - _round2(starting) - rounded_sum
        tolerance = Decimal("0.005") * (len(rows) + 2)
        if abs(residual) > tolerance:
            errors.append(
                f"{currency}: rounding residual {residual} exceeds tolerance {tolerance} "
                f"(rounded transactions {rounded_sum} vs ending-starting "
                f"{_round2(ending) - _round2(starting)})"
            )
        elif residual != 0:
            rows.append(
                OutputRow(
                    date=statement.period_end,
                    amount=residual,
                    description=ROUNDING_DESCRIPTION,
                    reference="ROUNDING",
                    source_section="",
                )
            )
            notes.append(f"synthetic ROUNDING row: {residual}")

        results.append(
            CurrencyResult(
                currency=currency,
                rows=rows,
                starting_cash=starting,
                ending_cash=ending,
                notes=notes,
            )
        )

    if errors:
        lines = [f"input rejected: cash does not reconcile ({len(errors)} problem(s)):"]
        lines += [f"  - {e}" for e in errors]
        raise ReconciliationError("\n".join(lines))

    return results
