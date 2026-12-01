# IBKR-to-Xero

Convert an Interactive Brokers **Activity Statement** into per-currency CSV files ready for
import into [Xero](https://www.xero.com/) (or any tool that accepts Xero's bank-statement
CSV format) — with **strict cash reconciliation** built in.

```
*Date,*Amount,Payee,Description,Reference,Cheque Number
2026-06-12,21749.53,Interactive Brokers,-100 ABCD price: 217.5 comm: -0.47,STOCK,
2026-06-19,0,Interactive Brokers,+1 WXYZ 18JUN26 95 C (expired),OPTION,
2026-06-26,31.15,Interactive Brokers,-1 EFGH 16JUL26 130 C price: 0.35 comm: -3.85 (incl. GST),OPTION,
2026-06-15,-60000,Interactive Brokers,Disbursement,,
2026-06-03,-1108.33,Interactive Brokers,AUD Debit Interest for May-2026,,
```

## Why

Feeding brokerage activity into accounting software by hand is tedious and error-prone.
The IB Activity Statement contains everything needed, but as a single multi-section CSV
mixing many currencies with base-currency summaries. IBKR-to-Xero extracts the actual cash
movements per currency and — crucially — **proves that they add up before writing anything**:

> For every currency: `Starting Cash + Σ(transactions) = Ending Cash`
> (as reported by the statement's own Cash Report section).

If anything doesn't reconcile — an unexplained cash component, an unsupported trade type,
a residual beyond rounding tolerance — the input is **rejected with a detailed report and
no output is written**. Wrong output is worse than no output.

## What it handles

| Statement section | Becomes |
|---|---|
| Trades — Stocks, Bonds, Options | `{±qty} {symbol} [(event)] price: {price} comm: {comm} [(qualifiers)]`, tagged `STOCK`/`BOND`/`OPTION` |
| Trades — Forex | a transfer: one leg in each currency's file, tagged `FX`; USD commission row tagged `FX-FEE` |
| Trades — Futures | per-trade `{±qty} {symbol} commission: {comm}` rows only (notional never touches cash), tagged `FUTURE`; P/L via the `MTM` line |
| Corporate Actions | share movements and residual cash payments, tagged `CORP` |
| Deposits & Withdrawals | description passed through |
| Fees | description passed through |
| Dividends (incl. payments in lieu) | description passed through |
| Withholding Tax | description passed through |
| Interest (incl. bond coupons and accrued interest) | description passed through |

All trades share one description grammar: the signed quantity is the direction (`+210`
buys, `-100` sells), zero fields are omitted (an expiry shows no price, a free trade no
commission), and lifecycle events from the statement's `Code` column appear in
parentheses (`expired`, `assigned`). The instrument type lives in the `Reference` column,
so Xero bank rules can match on it directly.

The commission qualifiers are only stated when verified against the Cash Report:
`(incl. GST)` appears on every commission of a currency whose embedded GST cross-checks
as exactly 10% of the Commissions component, and `(incl. stamp duty {amt})` breaks out
per-trade transaction fees (e.g. HK stamp duty) that IB embeds in each trade's
commission — the tool attributes them via the Transaction Fees section, which it
cross-checks against the Cash Report instead of double-counting.

Synthetic lines may be appended, clearly tagged in the `Reference` column so they can be
reviewed:

- **`MTM`** — `Cash Settling MTM` (futures cash mark-to-market): the statement reports it
  as a period total with no per-transaction rows, so it is emitted as one line dated at the
  period end.
- **`GST`** — GST charged on account fees is reported only as a period total (never as
  dated rows; IB itemises it only in its separate *Statement of Funds* report). The tool
  verifies the amount is exactly 10% GST on specific `Fees` rows and lists those rows in
  the run report (or flags the combination as ambiguous), then emits the total as one
  line. The rest of the GST component must be 10% of trade commissions, already embedded
  in the trade rows. GST that cannot be verified this way rejects the input unless
  `--accept-unattributed-gst` is given; either way a strict envelope check against the
  Cash Report's GST component applies.
- **`ROUNDING`** — the residual from rounding full-precision IB amounts to 2 decimal
  places, only when nonzero and within a strict tolerance (½ cent per line). Anything
  larger is treated as an error and rejects the input.

Currencies with no cash activity produce no file. Base-currency summaries and FX
translation adjustments are intentionally ignored — every output file is purely in its own
currency.

## Install

### Download an installer (no Python needed)

Grab the installer for your platform from the
[latest release](https://github.com/skoulik/IBKR-to-Xero/releases/latest). Each one bundles
its own Python runtime and installs the desktop app with the `ibkr2xero` command-line tool
beside it. You choose whether a terminal finds the tool — on Windows the program folder is
added to `PATH`, on macOS `/usr/local/bin/ibkr2xero` links into the app — and, on Windows,
which shortcuts the app gets.

| Platform | File |
|---|---|
| Windows 10/11 (64-bit) | `IBKR-to-Xero-Setup-<version>-windows-x64.exe` |
| macOS 14.4 or later, Apple silicon | `IBKR-to-Xero-<version>-macos-arm64.pkg` |

Intel Macs are not supported by the installer; install from source there instead (below).

The macOS packages are signed and notarised by Apple, so they open without a warning.
**The Windows installer is not code-signed**, so SmartScreen says "Windows protected your
PC" on first run: click **More info**, then **Run anyway**.

Windows installs per-user by default and asks for no administrator rights; choose
"Install for all users" on the first page if you want it machine-wide.

**Uninstalling.** On Windows, use **Settings → Apps** as usual. macOS packages carry no
uninstaller — Apple provides no mechanism for one — so remove the files directly:

```sh
sudo rm -rf "/Applications/IBKR to Xero.app"
sudo rm -f /usr/local/bin/ibkr2xero
sudo pkgutil --forget com.skoulik.ibkr-to-xero.gui
sudo pkgutil --forget com.skoulik.ibkr-to-xero.cli
```

Dragging the app to the Trash removes the command-line tool as well, leaving its link in
`/usr/local/bin` pointing at nothing. The `pkgutil --forget` lines just clear
the receipt database, so skipping them leaves nothing working behind. Neither
platform stores settings or application data anywhere else — your output CSVs are the only
other files, wherever you chose to write them.

### Or install from source

Requires Python 3.12+. Runtime dependencies (`cryptography`, `keyring`, `duckdb`) are installed
by pip; on Windows x64 and Apple silicon DuckDB is this project's own build, downloaded from
its [`duckdb-2.0.0-httpfs`](https://github.com/skoulik/IBKR-to-Xero/releases/tag/duckdb-2.0.0-httpfs)
release.

```sh
git clone https://github.com/skoulik/IBKR-to-Xero.git
cd IBKR-to-Xero
pip install -e .
```

## Getting the statement

In the IB Client Portal, download an Activity Statement in **CSV** format:

1. Open **Performance & Reports → Statements**:

   ![Performance & Reports menu with Statements highlighted](resources/Step_01.jpg)

2. Under **Default Statements**, run the **Activity Statement**:

   ![Default Statements list with the Activity Statement Run button highlighted](resources/Step_02.jpg)

3. Pick the period (e.g. a custom date range) and click **Download CSV**:

   ![Activity Statement dialog with Custom Date Range and Download CSV highlighted](resources/Step_03_csv.jpg)

## Usage

Once you have the statement CSV:

```sh
ibkr2xero statement.csv           # writes into statement/ next to the file
ibkr2xero statement.csv -o out/   # or into a chosen directory
```

Existing output files are never overwritten: the run aborts without writing anything
unless `--force-overwrite` is given.

The summary printed to the console is also saved into the output directory as
`ibkr2xero_report.txt` (with the statement name and a timestamp on top). Pick another
name with `-r`/`--report-name`, or turn the file off with `--no-save-report`. The report
counts as an output file: it is covered by the overwrite check, and nothing is saved
when the input is rejected.

Zero-amount transactions (e.g. option expiries) are included by default so the output
mirrors the statement; pass `-s`/`--skip-zero-transactions` to omit them (they carry no
cash and Xero discards them on import anyway).

A GST amount that cannot be verified as 10% GST on specific fee rows normally rejects
the input; pass `--accept-unattributed-gst` to accept it as a single lump-sum line
anyway (it must still fit inside the Cash Report's GST component).

```
account U1234567, period 2026-06-01 to 2026-06-30
  out\AUD.csv: 5 transactions, cash -12345.67 -> -23456.78
  out\USD.csv: 157 transactions, cash -5432.10 -> 8765.43
    note: synthetic MTM row for Cash Settling MTM: 2575
    note: synthetic ROUNDING row: -0.07
```

On reconciliation failure nothing is written and the exit code is 2:

```
error: input rejected: cash does not reconcile (1 problem(s)):
  - AUD: section 'Interest' transactions sum to -1108.34 but Cash Report says -1108.33 (off by -0.01)
no output files were written.
```

## Desktop GUI

A one-window desktop companion wraps the same engine: drop (or open) a statement,
tick the options, and get the report plus clickable links to the output files.
It enforces the identical contract — reconcile or write nothing.

The GUI is an optional extra (it pulls in Qt via PySide6):

```sh
pip install -e .[gui]
ibkr2xero-gui
```

Drop an Activity Statement CSV onto the window (or right-click → **Open…**),
adjust the options (skip zero-amount transactions, accept unattributed GST,
save report, output folder), and click **Convert**. On success the report is shown verbatim
with links that open each CSV and the saved report; on rejection the same area
shows the error and *"No output files were written."* The report file name stays
a CLI-only affordance (`-r`/`--report-name`); the GUI uses the default name and
the **Save report** checkbox.

![ibkr2xero desktop GUI](resources/gui.png)

## How reconciliation works

1. **Cash Report internal consistency** — per currency, starting cash plus all reported
   cash-flow components must equal ending cash.
2. **Component cross-checks** — every Cash Report component is matched against the sum of
   the transactions extracted from its section (e.g. *Trades (Sales) + Trades (Purchase) +
   Commissions + GST* must equal the net cash of all trade rows).
3. **Unknown components** — any Cash Report component the tool doesn't recognise, with a
   nonzero amount, rejects the input.
4. **Rounding control** — after rounding to 2 dp, the residual against
   `round(ending) − round(starting)` must stay within tolerance.

All money arithmetic uses `decimal.Decimal` end to end; floats never touch amounts.
All failures across all currencies are gathered into a single report.

## Development

```sh
pip install -e .[dev]
pytest
```

The test suite includes end-to-end tests that run against a real (private) statement in
`examples/`; that folder is gitignored, and those tests skip automatically when it is
absent.

## Roadmap

- More trade asset categories (warrants, structured products) as examples appear
- Web / Telegram bot front-end over the same library core
- Direct Xero API integration (skip the CSV import step)

See [TODO.md](TODO.md) for details.

## License

[MIT](LICENSE)
