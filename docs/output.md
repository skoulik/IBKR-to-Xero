# What the files contain

Each CSV is one currency's transactions in Xero's bank-statement format — `*Date`,
`*Amount`, `Payee` (always *Interactive Brokers*), `Description`, `Reference` — whether it
came from an export or a converted statement. Currencies with no cash activity get no file,
and nothing is converted between currencies: base-currency summaries and FX translation
adjustments are left out.

## What each kind of transaction becomes

| IBKR's section | Becomes |
|---|---|
| Trades — stocks, bonds, options | `{±qty} {symbol} [(event)] price: {price} comm: {comm} [(qualifiers)]`, tagged `STOCK`/`BOND`/`OPTION` |
| Trades — forex | a transfer: one leg in each currency's file, tagged `FX`; the USD commission row tagged `FX-FEE` |
| Trades — futures | per-trade `{±qty} {symbol} commission: {comm}` rows only (the notional never touches cash), tagged `FUTURE`; the P/L comes as the `MTM` line |
| Corporate actions | share movements and residual cash, tagged `CORP` |
| Deposits & withdrawals, fees, dividends, withholding tax, interest (bond coupons and accrued interest included) | IBKR's description, as it is |

All trades share one description: the signed quantity is the direction (`+210` buys, `-100`
sells), zero fields are left out (an expiry has no price, a free trade no commission), and
events from IBKR's codes appear in parentheses (`expired`, `assigned`). The instrument type
sits in the `Reference` column, so Xero's bank rules can match on it.

Qualifiers are stated only once verified against the Cash Report. `(incl. GST)` marks every
commission of a currency whose embedded GST is exactly 10% of its commissions.
`(incl. stamp duty {amt})` breaks out per-trade fees, such as Hong Kong stamp duty, that IBKR
includes in a trade's commission.

## The lines the tool adds

Some cash has no dated row of its own at IBKR. Lines the tool adds for it are tagged in the
`Reference` column, so they can be reviewed:

- **`MTM`** — futures' *Cash Settling MTM*, the daily mark-to-market. In an export it is one
  line per currency, dated at the export's last day, summed from the days IBKR reported in
  the export's range. A converted statement has only a period total, so it is one line at the
  statement's end.
- **`GST`** — *in exports there is none*: a Flex report names the fee each GST charge was
  levied on, so the GST is added to that fee's line, which says `(incl. GST {amt})`. An
  Activity Statement gives only a period total. The tool checks that it is exactly 10% of
  specific fee lines — when only one set of lines fits, they then say `(excl. GST {amt})` —
  and adds it as one `GST` line at the statement's end. GST it cannot attribute rejects the statement, unless
  `--accept-unattributed-gst` accepts it as that one line.
- **`ROUNDING`** — IBKR's amounts carry more decimals than a bank line. Rows are rounded to the
  cent, and a `ROUNDING` line, only when nonzero, keeps the file's total equal to IBKR's
  change in cash to the cent. In exports this holds at each export's end, so Xero's balance
  stays equal to IBKR's cash after each import.

## How reconciliation works

Nothing is written unless all of these hold, for every currency:

1. **The Cash Report adds up**: starting cash plus every reported cash component equals
   ending cash.
2. **Each component matches its transactions**: for example, *Trades (Sales) + Trades
   (Purchase) + Commissions + GST* equals the net cash of all trade rows.
3. **No unknown components**: a Cash Report component the tool does not recognise, with a
   nonzero amount, rejects the input.
4. **Rounding stays within tolerance**: half a cent per line at most; anything larger is an
   error.

All amounts are exact decimals end to end, never floating point. Every problem across every
currency is reported together, and no file is written.
